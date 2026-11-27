from __future__ import annotations

import faulthandler
import gzip
import json
import os
import re
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from collections import Counter
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from fresherpilot.apply import applicant
from fresherpilot.outreach import contacts
from fresherpilot.jobs import dashboard
from fresherpilot.jobs import live_poller, llm_filter
from fresherpilot.outreach import messages as outreach
from fresherpilot.core import search_config as cfg
from fresherpilot.core import users
from fresherpilot.jobs import visited
from fresherpilot.outreach import websearch
from fresherpilot.jobs.apify_jobs import fetch_latest_jobs, load_cache, load_cache_shared
from fresherpilot.jobs.ranker import strip_html

ROOT = Path(__file__).resolve().parents[1]
# If the process ever dies from a native crash, the stack of every thread is written here.
faulthandler.enable(open(ROOT / "crash.log", "a", encoding="utf-8"), all_threads=True)
STATIC = ROOT / "web"

app = FastAPI(title="FresherPilot")
class _FreshStatic(StaticFiles):
    """Static files with Cache-Control: no-cache: the browser asks every time (a cheap 304 when unchanged) instead of
    showing a stale page/stylesheet after an update (Nov 6 2026: new HTML with the old CSS looked broken)."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


app.mount("/static", _FreshStatic(directory=STATIC), name="static")
# The autofill browser extension calls this local API from its background worker.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^(chrome-extension|moz-extension)://.*$|^http://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_methods=["*"],
    allow_headers=["*"],
)

# Two independent background jobs: fetching (scraping the boards) and the AI checker. Fetching is
# never blocked by a long AI-check backlog; the checker picks up newly fetched jobs by itself.
# Each user has their own fetch + checker state (and they run with that user's keys and files).
_tasks: dict[str, dict[str, dict[str, Any]]] = {}
_task_lock = threading.Lock()


def _T() -> dict[str, dict[str, Any]]:
    return _tasks.setdefault(users.current() or "_", {
        "fetch": {"running": False, "done": 0, "total": 0, "waiting": [], "started": None, "error": None},
        "check": {"running": False, "stage": "idle", "done": 0, "total": 0, "error": None, "paused_until": 0.0},
    })


def _status() -> dict[str, Any]:
    live = live_poller.status()
    return {"fetch": dict(_T()["fetch"]), "check": dict(_T()["check"]), "live": live,
            "running": _T()["fetch"]["running"] or _T()["check"]["running"] or bool(live.get("busy"))}


def _normalized_jobs(payload: dict | None) -> list[dict[str, Any]]:
    return [
        {**job, "title": strip_html(job.get("title") or ""), "description": strip_html(job.get("description") or "")}
        for job in (payload or {}).get("jobs") or []
    ]


def _normalize_job(job: dict[str, Any]) -> dict[str, Any]:
    return {**job, "title": strip_html(job.get("title") or ""), "description": strip_html(job.get("description") or "")}


def _jobs_by_uids(uids: set[str]) -> list[dict[str, Any]]:
    """Only the wanted jobs, cleaned. Cleaning all ~24k (87 MB of descriptions) for one lookup cost 3-5 s per call."""
    jobs = (load_cache_shared() or {}).get("jobs") or []
    return [_normalize_job(j) for j in jobs if f"{j.get('source')}:{j.get('id')}" in uids]


_RATED: dict[str, tuple[float, int, set[str]]] = {}


def _unrated_jobs() -> list[dict[str, Any]]:
    """Jobs the AI has not rated yet (cleaned). A job rated once stays rated until the search settings change or verdicts
    are removed, so only new / unrated jobs are looked at again: a full pass over ~24k jobs cost ~6 s of CPU, every 20 s."""
    uid = users.current() or ""
    p = users.path("search_prefs.json")
    stamp = p.stat().st_mtime if p.exists() else 0.0
    n_verdicts = len(llm_filter._load_cache())
    st = _RATED.get(uid)
    if not st or st[0] != stamp or n_verdicts < st[1]:
        st = (stamp, n_verdicts, set())
    st = (st[0], n_verdicts, st[2])
    _RATED[uid] = st
    rated, out = st[2], []
    for j in (load_cache_shared() or {}).get("jobs") or []:
        key = f"{j.get('source')}:{j.get('id')}"
        if key in rated:
            continue
        nj = _normalize_job(j)
        if llm_filter.cached_verdict(nj) is None:
            out.append(nj)
        else:
            rated.add(key)
    return out


_LAST_TRIM = 0.0
TRIM_AFTER_DAYS = 4
TRIM_TO_CHARS = 1500  # what duplicate detection compares (_same_post), so reposts still match


def _trim_old_rejects(dry_run: bool = False) -> dict[str, int]:
    """Shorten the description of jobs that are old, rejected and not opened by you: they were ~40% of the 100 MB jobs file,
    which every list / autofill / AI-check pass had to load. The verdict key of the FULL text is stored as `_vk`
    (llm_filter.job_key uses it), so no verdict is lost and nothing is re-checked."""
    from fresherpilot.jobs import apify_jobs

    cutoff = (datetime.now(timezone.utc) - timedelta(days=TRIM_AFTER_DAYS)).isoformat()
    seen_all = visited.load_all()
    apps = applicant.applications()
    done = saved = 0
    with apify_jobs._CACHE_LOCK:
        payload = apify_jobs.load_cache()
        for j in (payload or {}).get("jobs") or []:
            desc = j.get("description") or ""
            if len(desc) <= TRIM_TO_CHARS + 200 or j.get("_vk") or (j.get("first_seen") or "9") >= cutoff:
                continue
            nj = _normalize_job(j)
            v = llm_filter.cached_verdict(nj)
            if not v or v.get("decision") == "keep" or visited.uid(j) in apps or visited.visited_at(nj, seen_all):
                continue
            key = llm_filter.job_key(nj)
            short = {**j, "description": desc[:TRIM_TO_CHARS], "_vk": [llm_filter.PROMPT_VERSION, key]}
            v2 = llm_filter.cached_verdict(_normalize_job(short))  # the rules also read the description: same answer or leave it whole
            if not v2 or (v2.get("decision"), v2.get("category")) != (v.get("decision"), v.get("category")):
                continue
            j["description"] = short["description"]
            j["_vk"] = short["_vk"]
            j["description_trimmed"] = True
            done += 1
            saved += len(desc) - TRIM_TO_CHARS
        if done and not dry_run:
            users.write_atomic(apify_jobs._cache_path(), json.dumps(payload, indent=2))
    return {"trimmed": done, "chars_saved": saved}


def _archive_old_jobs() -> dict[str, Any]:
    """Jobs older than 3 days go to cold storage (users/<id>/archive); the live list stays small and fast."""
    from fresherpilot.jobs import archive

    try:
        r = archive.run()
    except Exception as exc:  # never break the checker over housekeeping
        print(f"[archive] failed: {exc}", flush=True)
        return {"error": str(exc)}
    if r.get("archived"):
        _PACK_MEMO.clear()
        _LIGHT.clear()
        print(f"[archive] moved {r['archived']} jobs older than {r['days']} days to {r.get('file')} ({r.get('mb_saved')} MB of text)", flush=True)
    try:   # verdicts of jobs no longer in the live list follow them to cold storage (the file every AI batch rewrites stays small)
        live_jobs = load_cache_shared().get("jobs") or []
        v = llm_filter.prune({llm_filter.job_key(j) for j in _normalized_jobs({"jobs": live_jobs})})
        if v.get("pruned"):
            print(f"[archive] moved {v['pruned']} old AI verdicts to {v.get('file')} ({v['kept']} kept)", flush=True)
            r["verdicts_pruned"] = v["pruned"]
    except Exception as exc:  # noqa: BLE001
        print(f"[archive] verdict prune skipped: {exc}", flush=True)
    return r


def _archive_loop() -> None:
    from fresherpilot.core import power

    time.sleep(90)  # let the first page load and the readers settle
    while True:
        power.wait_on()
        _archive_old_jobs()
        try:   # logs / evidence folders older than 14 days, oversized logs trimmed (they grew without limit)
            from fresherpilot.core import retention

            r = retention.run()
            if any(r.values()):
                print(f"[retention] {r}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[retention] skipped: {exc}", flush=True)
        time.sleep(6 * 3600)


@app.post("/api/archive/run")
def archive_run(dry_run: bool = False, days: int = 3) -> dict:
    from fresherpilot.jobs import archive

    if dry_run:
        return archive.run(days=days, dry_run=True)
    return _archive_old_jobs() if days == 3 else archive.run(days=days)


@app.get("/api/archive/search")
def archive_search(q: str = "", limit: int = 40) -> dict:
    from fresherpilot.jobs import archive

    return {"results": archive.search(q, min(limit, 100)), **archive.totals()}


_LIGHT: dict[str, Any] = {}


def _light_jobs() -> list[dict[str, Any]]:
    """Title / url / employer of every saved job (+ the raw job), rebuilt only when the jobs file was re-read."""
    payload = load_cache_shared() or {}
    hit = _LIGHT.get("hit")
    if hit and hit[0] is payload:
        return hit[1]
    light = [{"source": j.get("source"), "id": j.get("id"), "url": j.get("url"), "title": strip_html(j.get("title") or ""),
              "company": j.get("company"), "employer": contacts.resolve_company(j), "_raw": j} for j in payload.get("jobs") or []]
    _LIGHT["hit"] = (payload, light)
    return light


def _job_by_uid_fast(uid: str) -> dict[str, Any] | None:
    found = _jobs_by_uids({uid})
    return found[0] if found else None


# Jobs per AI step; results appear in the list after each step. 30, not 10: the free title rules drop
# about half, and with only 10 the facts calls held 3-5 jobs each, so the ~900-token instructions were
# re-sent for every few jobs (and the 60-title screen got 10). Fuller calls = fewer tokens per job.
AI_BATCH = 30
_contacts_thread: threading.Thread | None = None


def _prefetch_contacts(jobs: list[dict[str, Any]]) -> None:
    """Look up people to contact in its own thread, so it never blocks fetching or the AI check."""
    global _contacts_thread
    from fresherpilot.core import power

    if not power.is_on() or (_contacts_thread and _contacts_thread.is_alive()):
        return
    _contacts_thread = users.thread(contacts.prefetch, jobs)


def _run_fetch() -> None:
    try:
        started = time.time()
        fetch_latest_jobs(progress=lambda d, n, pending: _T()["fetch"].update(
            done=d, total=n, waiting=[p.capitalize() for p in pending], started=started))
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        _T()["fetch"]["error"] = str(exc)
    finally:
        _T()["fetch"].update(running=False, waiting=[], started=None)
    _T()["check"]["paused_until"] = 0.0
    _start_checker()  # check the new jobs


def _newest_first(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Newest posting first; jobs without a date by when we first saw them (latest first)."""
    jobs = sorted(jobs, key=lambda j: j.get("first_seen") or "", reverse=True)
    return sorted(jobs, key=lambda j: j.get("posted_days") if j.get("posted_days") is not None else 99)


def _check_chunk(batch: list[dict[str, Any]], key_index: int, prefer: str = "groq") -> dict[str, str]:
    """The full AI check of a few jobs, starting with one key of `prefer` (the others are fallback)."""
    llm_filter.use_key(key_index, prefer)
    errors: dict[str, str] = {}
    llm_filter.prescreen(batch)  # board data + title screen: cheap rejects
    errors.update(llm_filter.judge_jobs(batch))
    errors.update(llm_filter.judge_intern_credit(batch))  # 1-year jobs: do internships count?
    errors.update(llm_filter.judge_fit(batch))
    errors.update(llm_filter.judge_instructions(batch))
    return errors


def _check_parallel(batch: list[dict[str, Any]], on_chunk=None) -> dict[str, str]:
    """Check the batch with one worker per Groq key, plus NVIDIA workers for big backlogs. Workers take
    10 jobs at a time from a shared queue, so a slow key never holds up the rest; on_chunk(jobs) runs
    after every 10 (progress + Telegram alerts as results come in). Measured Nov 4 (Groq used up, all
    NVIDIA): 300 jobs in 181 s with the NVIDIA workers vs 279 s without."""
    import contextvars
    from collections import deque
    from concurrent.futures import ThreadPoolExecutor

    chunks: deque = deque(batch[i : i + llm_filter.BATCH_SIZE] for i in range(0, len(batch), llm_filter.BATCH_SIZE))
    # Groq workers take the newest chunks (fastest: ~2-4 s per call). NVIDIA workers (~15 s per call) join only
    # for a backlog bigger than Groq clears quickly, and take the OLDEST chunks, so fresh jobs never wait on them.
    n_groq, n_nv = llm_filter.groq_key_count(), llm_filter.nvidia_key_count()
    total = len(chunks)
    slots = [("groq", i) for i in range(min(n_groq, total))]
    if not slots and n_nv:
        slots = [("nvidia", 0)]  # no Groq key: NVIDIA does it all
    if n_groq and total > 2 * n_groq:
        slots += [("nvidia", i) for i in range(min(n_nv, total - 2 * n_groq))]
    slots = slots or [("groq", 0)]
    workers = len(slots)
    errors: dict[str, str] = {}
    limit_hit: list[Exception] = []

    def work(slot: tuple[str, int]) -> None:
        prefer, key_index = slot
        while not limit_hit:
            try:  # newest first for Groq; NVIDIA eats the backlog from the old end
                chunk = chunks.popleft() if prefer == "groq" or len(slots) == 1 else chunks.pop()
            except IndexError:
                return
            try:
                errors.update(_check_chunk(chunk, key_index, prefer))
            except llm_filter.DailyLimitReached as exc:
                limit_hit.append(exc)
                return
            if on_chunk:
                on_chunk(chunk)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(contextvars.copy_context().run, work, slot) for slot in slots]
        for f in futures:
            f.result()
    if limit_hit:
        raise limit_hit[0]
    return errors


def _alert(jobs: list[dict[str, Any]]) -> None:
    """Send new approved jobs to Telegram in its own thread (never slows the AI check)."""
    from fresherpilot.outreach import telegram_bot

    def run() -> None:
        try:
            telegram_bot.notify_new(jobs)
        except Exception:  # noqa: BLE001
            traceback.print_exc()

    users.thread(run)


def _run_checker() -> None:
    """Keep checking unchecked jobs (newest first) until none are left or the AI quota runs out,
    one worker per Groq key. New jobs from a fetch that happens meanwhile are picked up automatically."""
    from fresherpilot.apply import autoapply

    errors: dict[str, str] = {}
    checked = 0
    try:
        reopened = llm_filter.reopen_stale_board_rejects(_normalized_jobs(load_cache()))
        if reopened:
            _RATED.pop(users.current() or "", None)  # their verdicts were removed: look at every job again
            print(f"[ai check] {reopened} job(s) rejected for free under an older rule are re-opened for the AI", flush=True)
        from fresherpilot.core import power

        while True:
            if not power.is_on():   # paused: the check ends; the AI consumer starts it again when the system is on
                break
            # (Nov 24: this used to WAIT while auto-apply ran. Live apply starts batches back to back, so new jobs were not rated and no
            # alert went out for as long as applying went on. Finding and alerting jobs comes first; both share the key pool instead.)
            unchecked = [j for j in _unrated_jobs() if llm_filter.job_key(j) not in errors]
            if not unchecked:
                break
            _T()["check"].update(stage="ai_check", total=checked + len(unchecked), done=checked)
            batch = _newest_first(unchecked)[:AI_BATCH * max(1, llm_filter.groq_key_count() + llm_filter.nvidia_key_count())]
            progress = {"done": checked}

            def chunk_done(chunk: list[dict[str, Any]]) -> None:
                progress["done"] += len(chunk)
                _T()["check"].update(done=progress["done"])
                _alert(chunk)  # Telegram: the approved ones, as soon as they're checked

            errors.update(_check_parallel(batch, chunk_done))
            checked += len(batch)
            _T()["check"].update(done=checked)
        global _LAST_TRIM
        if time.time() - _LAST_TRIM > 6 * 3600:
            _archive_old_jobs()  # old rejected jobs keep only the first 1500 characters
            _LAST_TRIM = time.time()
            trimmed = _trim_old_rejects()
            if trimmed["trimmed"]:
                print(f"[jobs file] shortened {trimmed['trimmed']} old rejected job(s), {trimmed['chars_saved'] // 1_000_000} MB less", flush=True)
        if errors:
            _T()["check"]["error"] = f"AI check failed for {len(errors)} job(s); they stay 'Pending AI check' and are retried later."
        seen_all = visited.load_all()
        approved_new = [j for j in _normalized_jobs(load_cache())
                        if (llm_filter.cached_verdict(j) or {}).get("decision") == "keep" and not visited.visited_at(j, seen_all)]
        if approved_new:
            _prefetch_contacts(approved_new)
    except llm_filter.DailyLimitReached:
        left = len(_unrated_jobs())
        _T()["check"]["error"] = (f"Every AI key is used up or busy right now. {left} job(s) stay 'Pending AI check' and are "
                           "checked again in 5 minutes.")
        # 5 min, not 30: this is also raised when every key is only busy for the minute (alerts must not wait 30 min)
        _T()["check"]["paused_until"] = time.time() + 5 * 60
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        _T()["check"]["error"] = str(exc)
        _T()["check"]["paused_until"] = time.time() + 5 * 60
    finally:
        _T()["check"].update(running=False, stage="idle")


def _start_fetch() -> bool:
    from fresherpilot.core import power

    if not power.is_on():
        return False
    with _task_lock:
        if _T()["fetch"]["running"]:
            return False
        _T()["fetch"].update(running=True, error=None, done=0, total=0, waiting=[], started=time.time())
    users.thread(_run_fetch)
    return True


def _setup_missing() -> str | None:
    """Why the AI check can't run yet for this user (no AI key / no resume), or None."""
    from fresherpilot.jobs import candidate

    if not (users.key("GROQ_API_KEY") or users.key("NVIDIA_API_KEY")):
        return "Add your free Groq API key in Settings so the AI can check which jobs fit you."
    try:
        has_resume = candidate._resume_path().exists()
    except Exception:  # noqa: BLE001
        has_resume = False
    if not has_resume and not users.prefs().get("skills"):
        return "Add your resume (Settings → Upload a new resume) so jobs can be matched to you."
    return None


def _start_checker() -> bool:
    from fresherpilot.core import power

    if not power.is_on():
        return False
    missing = _setup_missing()
    if missing:
        _T()["check"].update(error=missing)
        return False
    with _task_lock:
        if _T()["check"]["running"] or time.time() < _T()["check"].get("paused_until", 0):
            return False
        _T()["check"].update(running=True, error=None, done=0, total=0, stage="starting")
    users.thread(_run_checker)
    return True


# Which copy of a duplicated job is shown: the company's own page first, then the bigger boards.
_SOURCE_RANK = {"Careers": 0, "LinkedIn": 1, "Naukri": 2, "Wellfound": 3, "Indeed": 4, "Internshala": 5,
                "Cutshort": 6, "Telegram": 7, "Freehire": 8}


def _collapse_duplicates(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The same job from several boards or reposted (same cleaned company + title, or the same
    description: visited.keys) is listed once; the other copies go in its "also_on" links."""
    parent = list(range(len(jobs)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first: dict[str, int] = {}
    for i, job in enumerate(jobs):
        if job["status"] == "reject":
            continue
        for k in visited.keys(job)[2:]:
            if k in first:
                parent[find(i)] = find(first[k])
            else:
                first[k] = i
    groups: dict[int, list[int]] = {}
    for i, job in enumerate(jobs):
        if job["status"] != "reject":
            groups.setdefault(find(i), []).append(i)
    hidden: set[int] = set()
    for members in groups.values():
        if len(members) < 2:
            continue
        best = min(members, key=lambda i: (jobs[i]["status"] != "keep", _SOURCE_RANK.get(jobs[i].get("source"), 9),
                                            -len(jobs[i].get("description") or "")))
        others = [i for i in members if i != best]
        jobs[best]["also_on"] = [{"source": jobs[i].get("source"), "url": jobs[i].get("url"), "uid": jobs[i]["uid"],
                                  "company": jobs[i].get("company")} for i in others]
        if not jobs[best].get("visited_at"):
            jobs[best]["visited_at"] = next((jobs[i]["visited_at"] for i in others if jobs[i].get("visited_at")), None)
        hidden.update(others)
    return [job for i, job in enumerate(jobs) if i not in hidden]


def _pack(payload: dict | None, slim: bool = False) -> dict[str, Any]:
    jobs = _normalized_jobs(payload)
    seen = visited.backfill(jobs, visited.load_all())  # once: old visited jobs also match their reposts
    apps = applicant.applications()
    reached = outreach.sent_by_job()
    for job in jobs:
        verdict = llm_filter.cached_verdict(job) or {}
        job["uid"] = visited.uid(job)
        job["visited_at"] = visited.visited_at(job, seen)
        job["status"] = verdict.get("decision", "unchecked")  # keep | reject | unchecked
        job["ai_category"] = verdict.get("category")
        job["ai_reason"] = verdict.get("reason")
        job["ai_years"] = verdict.get("min_years_required")
        job["ai_freshers"] = verdict.get("freshers_welcome")
        job["ai_evidence"] = verdict.get("experience_evidence")
        job["ai_employment"] = verdict.get("employment_type")
        job["ai_seniority"] = verdict.get("seniority")
        job["ai_role"] = verdict.get("role_type")
        job["ai_fit"] = verdict.get("fit")
        job["ai_stack"] = verdict.get("main_stack") or []
        job["ai_fit_reason"] = verdict.get("fit_reason")
        job["ai_intern_credit"] = verdict.get("intern_credit")
        job["apply_instructions"] = verdict.get("apply_instructions")
        # kept although years are listed: the post says skilled freshers are welcome (chip + alert line)
        listed = (verdict.get("min_years_required") or 0) >= 1 or bool(re.match(r"\s*[1-9]\d*\s*(?:-\s*\d+\s*|\+\s*)years", str(job.get("experience") or "")))
        job["open_to_skilled"] = ((verdict.get("experience_evidence") or "the post welcomes freshers")
                                  if (job["status"] == "keep" and listed and verdict.get("freshers_welcome")) else None)
        job["contacts_summary"] = contacts.summary(job) if job["status"] != "reject" else None
        job["employer"] = contacts.resolve_company(job)  # real employer; "" when the board hides it
        job["application"] = apps.get(job["uid"])
        job["outreach"] = reached.get(job["uid"])
    jobs = _newest_first(_collapse_duplicates(jobs))
    if slim:  # the web list: ~12k jobs x full text was 56 MB per load (Nov 6 2026). Rejected jobs load their text on demand.
        for j in jobs:
            d = j.get("description") or ""
            if j["status"] == "reject":
                j["description"], j["lazy_description"] = "", bool(d)
                for k in ("skills", "work_type", "blog_url", "apply_instructions", "contacts_summary", "outreach", "application",
                          "ai_evidence", "ai_stack", "ai_intern_credit", "ai_fit_reason"):
                    j.pop(k, None)
            elif len(d) > 6000:
                j["description"], j["lazy_description"] = d[:6000] + "…", True
    counts = Counter(j["status"] for j in jobs)
    return {
        "fetched_at": (payload or {}).get("fetched_at"),
        "raw_counts": (payload or {}).get("raw_counts") or {},
        "errors": (payload or {}).get("errors") or {},
        "total_fetched": len(jobs),
        "total_kept": counts["keep"],
        "total_rejected": counts["reject"],
        "total_unchecked": counts["unchecked"],
        "search_provider": websearch.provider(),
        "total_new": sum(1 for j in jobs if j["status"] == "keep" and not j["visited_at"]),
        "rejected_by_category": dict(Counter(j["ai_category"] for j in jobs if j["status"] == "reject")),
        "fetch_report": (payload or {}).get("fetch_report") or {},
        "skipped_sources": (payload or {}).get("skipped_sources") or [],
        "no_apify_credit": (payload or {}).get("no_apify_credit") or [],
        "extension_sweeps": (payload or {}).get("extension_sweeps") or {},
        "task": _status(),
        "jobs": jobs,
    }


# ---------------------------------------------------------------- accounts
#
# Every /api call runs for the logged-in user: the session cookie (the app) or the X-JF-Token header
# (the browser extension). Pages redirect to /login when nobody is logged in.

PUBLIC = ("/api/auth/", "/api/health", "/static/", "/login", "/favicon", "/privacy", "/terms")
COOKIE = "jf_session"


class UserContext:
    """Pure ASGI middleware: sets the current user for the whole request (incl. its worker thread)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers") or []}
        cookies = dict(c.strip().split("=", 1) for c in headers.get("cookie", "").split(";") if "=" in c)
        token = headers.get("x-jf-token") or cookies.get(COOKIE)
        uid = users.session_user(token)
        path = scope.get("path", "")
        if users.local_mode() and _from_this_computer(scope, headers):
            if uid and uid == users.owner_id():
                users.remember_local(token)  # next time: no sign-in needed
            elif not uid and not path.startswith("/api/auth/"):
                local = users.local_token()  # local mode: the owner, without a sign-in page
                if local:
                    uid, token = users.session_user(local), local
                    scope = {**scope, "headers": [h for h in scope.get("headers") or [] if h[0].lower() != b"cookie"]
                             + [(b"cookie", f"{COOKIE}={local}".encode())]}
                    send = _add_cookie(send, local)
        if not uid and not path.startswith(PUBLIC):
            if path.startswith("/api/"):
                return await JSONResponse({"detail": "Please log in"}, status_code=401)(scope, receive, send)
            if path in ("/", "/onboarding", "/account") or path.endswith(".html"):
                return await RedirectResponse("/login")(scope, receive, send)
        reset = users.set_current(uid)
        try:
            await self.app(scope, receive, send)
        finally:
            users._current.reset(reset)


def _from_this_computer(scope, headers: dict[str, str]) -> bool:
    """A request from this PC itself, not one that came in through Cloudflare / a proxy."""
    client = (scope.get("client") or ("", 0))[0]
    proxied = any(h in headers for h in ("cf-connecting-ip", "x-forwarded-for", "cf-ray"))
    return client in ("127.0.0.1", "::1", "localhost") and not proxied


def _add_cookie(send, token: str):
    """Give the browser the automatic local session (so the extension can pick it up too)."""
    async def wrapped(message):
        if message["type"] == "http.response.start":
            headers = list(message.get("headers") or [])
            headers.append((b"set-cookie", f"{COOKIE}={token}; HttpOnly; Path=/; SameSite=lax; "
                                           f"Max-Age={users.SESSION_DAYS * 86400}".encode()))
            message = {**message, "headers": headers}
        await send(message)
    return wrapped


app.add_middleware(UserContext)
from starlette.middleware.gzip import GZipMiddleware  # noqa: E402

app.add_middleware(GZipMiddleware, minimum_size=1500)  # the job list is ~11 MB of JSON: ~1.5 MB compressed


@app.middleware("http")
async def slow_requests(request: Request, call_next):
    t0 = time.perf_counter()
    resp = await call_next(request)
    dt = time.perf_counter() - t0
    if dt > 1.0 and "/pending" not in request.url.path:  # the extension's long poll is meant to wait
        print(f"[slow] {request.method} {request.url.path} {dt:.1f}s", flush=True)
    return resp


@app.on_event("startup")
async def _lag_monitor() -> None:
    """Event-loop stalls are what the UI shows as latency spikes: when one lasts > 0.7 s, dump every thread's stack
    to logs/lag.txt so the culprit (a big JSON load, a regex pass...) is named instead of guessed."""
    import asyncio

    async def watch() -> None:
        while True:
            t0 = time.perf_counter()
            await asyncio.sleep(0.25)
            lag = time.perf_counter() - t0 - 0.25
            if lag > 0.7:
                print(f"[lag] event loop blocked {lag:.1f}s", flush=True)
                try:
                    with open(ROOT / "logs" / "lag.txt", "a", encoding="utf-8") as f:
                        f.write("\n===== " + datetime.now().isoformat(timespec="seconds") + f" lag {lag:.1f}s =====\n")
                        faulthandler.dump_traceback(file=f, all_threads=True)
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(5)

    asyncio.create_task(watch())


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if _https(request):
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return resp


def _https(request: Request) -> bool:
    """Behind Cloudflare the app sees http from cloudflared; the browser's scheme is in the headers."""
    return (request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
            or "https" in request.headers.get("cf-visitor", ""))


def _client_ip(request: Request) -> str:
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")


_failures: dict[str, list[float]] = {}


def _rate_limit(request: Request) -> None:
    """At most 10 failed sign-ins per IP in 15 minutes."""
    ip = _client_ip(request)
    recent = [t for t in _failures.get(ip, []) if time.time() - t < 900]
    _failures[ip] = recent
    if len(recent) >= 10:
        raise HTTPException(status_code=429, detail="Too many attempts. Try again in 15 minutes.")


def _failed(request: Request) -> None:
    _failures.setdefault(_client_ip(request), []).append(time.time())


def _token(request: Request) -> str | None:
    return request.headers.get("x-jf-token") or request.cookies.get(COOKIE)


@app.get("/")
def index():
    if not users.prefs().get("onboarded", True):
        return RedirectResponse("/onboarding")
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/login")
def login_page():
    if users.current() and users.local_mode():  # already signed in automatically (local mode)
        return RedirectResponse("/")
    return FileResponse(STATIC / "login.html", headers={"Cache-Control": "no-cache"})


@app.get("/onboarding")
def onboarding_page() -> FileResponse:
    return FileResponse(STATIC / "onboarding.html", headers={"Cache-Control": "no-cache"})


@app.get("/autoapply")
def autoapply_page() -> FileResponse:
    return FileResponse(STATIC / "autoapply.html", headers={"Cache-Control": "no-cache"})


@app.get("/account")
def account_page() -> FileResponse:
    return FileResponse(STATIC / "account.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/health")
def health() -> dict:
    """For uptime checks (public, no data)."""
    return {"ok": True}


@app.get("/favicon.ico")
def favicon() -> Response:
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="8" '
           'fill="#0f7b5f"/><text x="16" y="21" font-size="13" font-family="Arial" font-weight="700" '
           'fill="#fff" text-anchor="middle">JF</text></svg>')
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})


@app.get("/privacy")
def privacy_page() -> FileResponse:
    return FileResponse(STATIC / "privacy.html", headers={"Cache-Control": "no-cache"})


@app.get("/terms")
def terms_page() -> FileResponse:
    return FileResponse(STATIC / "terms.html", headers={"Cache-Control": "no-cache"})


class Credentials(BaseModel):
    username: str
    password: str
    consent: bool = False


class GoogleCredential(BaseModel):
    credential: str
    consent: bool = False


def _with_cookie(token: str, body: dict, request: Request) -> JSONResponse:
    resp = JSONResponse(body)
    resp.set_cookie(COOKIE, token, httponly=True, samesite="lax", secure=_https(request),
                    max_age=users.SESSION_DAYS * 86400)
    return resp


def _password_signup() -> bool:
    """Username/password sign-up: only for the very first account, unless FP_PASSWORD_SIGNUP=1.
    Everyone else joins with Google, and only if the owner invited their email."""
    return not users.list_usernames() or os.getenv("FP_PASSWORD_SIGNUP") == "1"


def _legal() -> dict[str, str]:
    return {"operator": os.getenv("FP_OPERATOR_NAME", "the owner of this FresherPilot instance"),
            "contact": os.getenv("FP_CONTACT_EMAIL", ""), "terms_version": users.TERMS_VERSION}


@app.get("/api/auth/state")
def auth_state() -> dict:
    return {"has_accounts": bool(users.list_usernames()), "local_mode": users.local_mode(),
            "google_client_id": os.getenv("GOOGLE_CLIENT_ID", "") if not users.local_mode() else "",
            "password_signup": _password_signup(), **_legal()}


def _verify_google(credential: str) -> dict[str, Any]:
    client_id = os.getenv("GOOGLE_CLIENT_ID", "")
    if not client_id:
        raise HTTPException(status_code=400, detail="Google sign-in isn't set up on this server (GOOGLE_CLIENT_ID).")
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    try:
        return id_token.verify_oauth2_token(credential, google_requests.Request(), client_id)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Google sign-in failed. Please try again.") from exc


@app.post("/api/auth/google")
def google_login(body: GoogleCredential, request: Request) -> JSONResponse:
    _rate_limit(request)
    info = _verify_google(body.credential)
    try:
        token, created = users.google_login(info, body.consent)
    except users.ConsentRequired as exc:
        return JSONResponse({"detail": str(exc), "consent_required": True}, status_code=428)
    except ValueError as exc:
        _failed(request)
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    uid = users.session_user(token)
    reset = users.set_current(uid)
    try:
        if created and not (users.get(uid)["owner"] and users.path("applicant_profile.json").exists()):
            users.save_prefs({"onboarded": False})
        nxt = "/" if users.prefs().get("onboarded", True) else "/onboarding"
    finally:
        users._current.reset(reset)
    return _with_cookie(token, {"user": users.get(uid), "next": nxt}, request)


@app.post("/api/auth/register")
def register(body: Credentials, request: Request) -> JSONResponse:
    _rate_limit(request)
    if not _password_signup():
        raise HTTPException(status_code=403, detail="This app is invite-only: sign in with Google using your invited email.")
    if not body.consent:
        raise HTTPException(status_code=400, detail="Please accept the Terms and Privacy Policy.")
    try:
        user = users.register(body.username, body.password, consent=True)
        token = users.login(body.username, body.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    reset = users.set_current(user["id"])
    try:
        onboarded = user["owner"] and users.path("applicant_profile.json").exists()  # owner with old data
        if not onboarded:
            users.save_prefs({"onboarded": False})
    finally:
        users._current.reset(reset)
    return _with_cookie(token, {"user": user, "next": "/" if onboarded else "/onboarding"}, request)


@app.post("/api/auth/login")
def do_login(body: Credentials, request: Request) -> JSONResponse:
    _rate_limit(request)
    try:
        token = users.login(body.username, body.password)
    except ValueError as exc:
        _failed(request)
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    uid = users.session_user(token)
    if users.local_mode():
        users.remember_local(token)  # the owner won't be asked again on this computer
    reset = users.set_current(uid)
    try:
        nxt = "/" if users.prefs().get("onboarded", True) else "/onboarding"
    finally:
        users._current.reset(reset)
    return _with_cookie(token, {"user": users.get(uid), "next": nxt}, request)


@app.post("/api/auth/logout")
def do_logout(request: Request) -> JSONResponse:
    users.logout(_token(request))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE)
    return resp


@app.get("/api/me")
def me(request: Request, response: Response) -> dict:
    uid = users.current()
    live_poller.ensure_running(_start_checker, _start_fetch)  # free boards, read all the time
    token = request.cookies.get(COOKIE)
    if token and users.touch(token):  # keep the login alive while the app is used
        response.set_cookie(COOKIE, token, httponly=True, samesite="lax", secure=_https(request),
                            max_age=users.SESSION_DAYS * 86400)
    user = users.get(uid) or {}
    from fresherpilot.jobs import candidate

    try:
        has_resume = candidate._resume_path().exists()
    except Exception:  # noqa: BLE001
        has_resume = False
    setup = {"ai_key": bool(users.key("GROQ_API_KEY") or users.key("NVIDIA_API_KEY")), "resume": has_resume}
    return {"user": user, "keys": users.keys_status(), "prefs": users.prefs(), "setup": setup,
            "extension_token": users.extension_token(_token(request)),
            "google_client_id": os.getenv("GOOGLE_CLIENT_ID", ""), **_legal(),
            "needs_consent": (user.get("consent") or {}).get("version") != users.TERMS_VERSION}


# ---------------------------------------------------------------- account: Google link, consent, data rights

@app.post("/api/account/google")
def link_google(body: GoogleCredential, request: Request) -> dict:
    try:
        return {"user": users.link_google(_token(request), _verify_google(body.credential))}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/account/consent")
def accept_terms() -> dict:
    users.record_consent(users.current())
    return {"user": users.get(users.current())}


@app.get("/api/account/export")
def export_data() -> Response:
    """Everything stored for this account, as a zip (right to access your data)."""
    uid = users.current()
    return Response(users.export_zip(uid), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="fresherpilot-{uid}.zip"'})


@app.post("/api/account/delete")
def delete_my_account(body: dict, request: Request) -> JSONResponse:
    """Delete this account and all its data (right to erasure). Needs {"confirm": "DELETE"}."""
    if body.get("confirm") != "DELETE":
        raise HTTPException(status_code=400, detail='Type DELETE to confirm.')
    uid = users.current()
    try:
        live_poller.stop(uid)
        users.delete_account(uid)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE)
    return resp


# ---------------------------------------------------------------- owner: invites and accounts

def _owner_only() -> None:
    if not (users.get(users.current()) or {}).get("owner"):
        raise HTTPException(status_code=403, detail="Only the owner can do this.")


@app.get("/api/admin/invites")
def get_invites() -> dict:
    _owner_only()
    return {"emails": users.allowed_emails(), "users": users.list_users()}


@app.put("/api/admin/invites")
def put_invites(body: dict) -> dict:
    _owner_only()
    emails = body.get("emails")
    if not isinstance(emails, list):
        raise HTTPException(status_code=400, detail="Expected {emails: [...]}")
    return {"emails": users.save_allowlist(emails), "users": users.list_users()}


@app.delete("/api/admin/users/{uid}")
def remove_user(uid: str) -> dict:
    _owner_only()
    try:
        live_poller.stop(uid)
        users.delete_account(uid)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"users": users.list_users()}


@app.put("/api/account/keys")
def put_keys(request: Request, body: dict) -> dict:
    try:
        return {"keys": users.save_keys(_token(request), body)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------------------------------------------------------- Telegram alerts


@app.get("/api/telegram")
def telegram_status() -> dict:
    from fresherpilot.outreach import telegram_bot

    return telegram_bot.status()


@app.post("/api/telegram/connect")
def telegram_connect() -> dict:
    from fresherpilot.outreach import telegram_bot

    try:
        return {"link": telegram_bot.connect_link()}
    except Exception as exc:  # noqa: BLE001 — bad token etc.
        raise HTTPException(status_code=400, detail=f"Telegram: {exc}") from exc


@app.post("/api/telegram/test")
def telegram_test() -> dict:
    from fresherpilot.outreach import telegram_bot

    if not telegram_bot.chat_id():
        raise HTTPException(status_code=400, detail="Not connected yet: press Connect Telegram first.")
    try:
        telegram_bot.test_message()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Telegram: {exc}") from exc
    return {"ok": True}


@app.put("/api/account/prefs")
def put_prefs(body: dict) -> dict:
    return {"prefs": users.save_prefs(body)}


class PasswordChange(BaseModel):
    old: str
    new: str


@app.post("/api/account/password")
def change_password(request: Request, body: PasswordChange) -> dict:
    try:
        users.change_password(_token(request), body.old, body.new)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}


@app.post("/api/onboarding/resume")
async def onboarding_resume(file: UploadFile | None = File(None), about: str = Form("")) -> dict:
    """Save the resume (PDF) or 'about me' text, and let the AI draft the profile + search settings."""
    from fresherpilot.apply import onboarding

    data = await file.read() if file is not None else b""
    if file is not None and len(data) > 8 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Resume too large (max 8 MB)")
    try:
        return onboarding.analyse(data, file.filename if file is not None else "", about)
    except llm_filter.DailyLimitReached as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/onboarding/save")
def onboarding_save(body: dict) -> dict:
    from fresherpilot.apply import onboarding

    return onboarding.save(body.get("profile") or {}, body.get("prefs") or {})


# The packed job list is expensive (~2-3 s for 12k jobs: HTML stripping, verdicts, duplicate collapsing) and the page
# asks again and again. Reuse the last result while none of the files it is built from has changed.
_PACK_MEMO: dict[tuple, dict] = {}


def _mt(name: str, root: bool = False) -> int:
    try:
        return (contacts.CACHE_PATH if root else users.path(name)).stat().st_mtime_ns
    except OSError:
        return 0


def _pack_key(extra: tuple = ()) -> tuple:
    return (users.current(), time.strftime("%Y-%m-%d"), _mt("jobs_cache.json"), _mt("llm_verdicts.json"), _mt("visited.json"),
            _mt("applications.json"), _mt("outreach_log.json"), _mt("contacts", True), *extra)


_BYTES_MEMO: dict = {}


def _warm_jobs() -> None:
    """Build the packed list and its gzipped bytes at startup, so the first page load is a memory read."""
    r = _cached_jobs_full(True)
    for rej in (False, True):
        data = r if rej else {**r, "jobs": [j for j in r.get("jobs", []) if j.get("status") != "reject"]}
        raw = json.dumps(data, separators=(",", ":"), default=str).encode("utf-8")
        _BYTES_MEMO[rej] = (r, raw, gzip.compress(raw, 5))


@app.get("/api/jobs")
def cached_jobs(request: Request, slim: bool = False, rejected: bool = True):
    """`rejected=false`: same payload without the filtered-out jobs (the new UI loads those on demand).
    The slim list is encoded + gzipped ONCE per change and served from memory (serialising 12 MB of JSON per request took ~2.5 s)."""
    result = _cached_jobs_full(slim)
    if not slim:
        return result if rejected else {**result, "jobs": [j for j in result.get("jobs", []) if j.get("status") != "reject"]}
    hit = _BYTES_MEMO.get(rejected)
    if hit is None or hit[0] is not result:
        data = result if rejected else {**result, "jobs": [j for j in result.get("jobs", []) if j.get("status") != "reject"]}
        raw = json.dumps(data, separators=(",", ":"), default=str).encode("utf-8")
        hit = _BYTES_MEMO[rejected] = (result, raw, gzip.compress(raw, 5))
    wants_gzip = "gzip" in request.headers.get("accept-encoding", "")
    return Response(hit[2] if wants_gzip else hit[1], media_type="application/json",
                    headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"} if wants_gzip else {"Vary": "Accept-Encoding"})


_REBUILDING: set = set()
_BUILT_AT: dict = {}


def _warm_bytes(result: dict, slim: bool) -> None:
    """Encode + gzip the slim payloads once, so a request is a memory read."""
    if not slim:
        return
    for rej in (False, True):
        data = result if rej else {**result, "jobs": [j for j in result.get("jobs", []) if j.get("status") != "reject"]}
        raw = json.dumps(data, separators=(",", ":"), default=str).encode("utf-8")
        _BYTES_MEMO[rej] = (result, raw, gzip.compress(raw, 5))


def _cached_jobs_full(slim: bool = False) -> dict:
    live_poller.ensure_running(_start_checker, _start_fetch)
    key = _pack_key((slim,))
    hit = _PACK_MEMO.get(key)
    if hit is not None:
        return hit
    # Stale-while-revalidate: the list is rebuilt (10-30 s with 24k jobs) whenever any verdict / mark is written, which is every few
    # seconds while the app works. Serve the last copy at once and rebuild in the background (Nov 19: the page waited 10-30 s per load).
    ukey = (key[0], slim)
    stale = next((v for k, v in _PACK_MEMO.items() if k[0] == key[0] and k[-1] == slim), None)
    if stale is not None and time.time() - _BUILT_AT.get(ukey, 0) < 600:
        if ukey not in _REBUILDING:
            _REBUILDING.add(ukey)

            def _bg() -> None:
                try:
                    _build_jobs(key, slim)
                finally:
                    _REBUILDING.discard(ukey)

            users.thread(_bg)
        return stale
    return _build_jobs(key, slim)


def _build_jobs(key: tuple, slim: bool) -> dict:
    payload = load_cache()
    # Unchecked jobs (new, or left over when Groq's daily limit ran out) start the checker; after a
    # quota error it waits 30 minutes before trying again.
    if (payload and not _T()["check"]["running"] and not os.getenv("JF_NO_AUTOCHECK")
            and _unrated_jobs()):
        _start_checker()
    result = _pack(payload, slim)
    for k in [k for k in _PACK_MEMO if k[0] == key[0] and k[-1] == slim]:
        del _PACK_MEMO[k]  # keep only the newest result per user and kind
    _PACK_MEMO[key] = result
    _BUILT_AT[(key[0], slim)] = time.time()
    _warm_bytes(result, slim)
    return result


@app.get("/api/job/description")
def job_description(uid: str) -> dict:
    """Full text of one job (the list sends rejected jobs without it)."""
    job = _job_by_uid_fast(uid)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found in the latest fetch")
    return {"uid": uid, "description": job.get("description") or ""}


@app.get("/api/usage")
def usage() -> dict:
    """Groq tokens used today, per AI step and per model."""
    return llm_filter.usage_today()


@app.get("/api/status")
def status() -> dict:
    return _status()


def _system() -> dict:
    """What the laptop system is doing, with EVIDENCE: each part reports its state and when it last worked. Nothing is shown green by default
    (Nov 24 audit: "All running" was the text shown whenever nothing was busy)."""
    from fresherpilot.apply import autoapply
    from fresherpilot.core import power
    from fresherpilot.outreach import telegram_bot

    now = time.time()
    pw = power.status()
    aa = autoapply.STATE
    poll = aa.get("poll_seen") or 0
    sync = getattr(telegram_bot, "SYNC_STATE", {}) or {}
    chk = _T()["check"]
    site = __import__("fresherpilot.apply.site_apply", fromlist=["status"]).status()

    def part(name: str, state: str, detail: str, last_ok: float | None = None) -> dict:
        return {"name": name, "state": state, "detail": detail, "last_ok": last_ok}

    if not pw["on"]:
        parts = [part("system", "paused", "Paused: nothing is read, checked or applied until you turn it on", pw["since"])]
    else:
        last = sync.get("last_ok") or 0
        cloud = part("cloud", "ok" if last and now - last < 360 else "late" if last and now - last < 900 else "down" if last else "unknown",
                     (f"jobs from the cloud synced {int((now - last) // 60)} min ago" if last else "no cloud sync yet since the app started")
                     + (f" · last error: {str(sync.get('last_error'))[:80]}" if sync.get("last_error") and now - (sync.get("last_error_at") or 0) < 900 else ""), last or None)
        ai = part("ai", "busy" if chk.get("running") else "late" if now < chk.get("paused_until", 0) else "bad" if chk.get("error") else "ok",
                  "rating new jobs" if chk.get("running") else f"AI limit reached, resumes {time.strftime('%H:%M', time.localtime(chk.get('paused_until', 0)))}"
                  if now < chk.get("paused_until", 0) else str(chk.get("error") or "nothing waiting")[:120], chk.get("finished_at"))
        ext = part("extension", "ok" if poll and now - poll < 90 else "down", "Chrome extension connected" if poll and now - poll < 90
                   else "Chrome / the extension is not answering (open Chrome with the FresherPilot extension)", poll or None)
        applying = part("apply", "busy" if aa.get("running") or site.get("running") else "ok",
                        "applying now" if aa.get("running") or site.get("running") else "idle (applies when new approved jobs arrive)" if autoapply.load_prefs().get("live_easy") else "automatic applying is off")
        stall = live_poller.stalled_boards()
        fo = live_poller.LAST_FAILOVER
        readers = part("readers", "late" if stall else "ok",
                       ("The cloud has brought no " + " or ".join(stall) + f" job for {int(live_poller.STALL_AFTER_S // 3600)}+ h"
                        + (": the laptop reads every board itself while the app is open" if fo.get("why") else ": the laptop takes over within 3 min"))
                       if stall else "every board arrives from the cloud")
        parts = [cloud, ai, ext, applying, readers, _coverage()]
    return {"power": pw, "parts": parts, "at": now}


_COVER_MEMO: dict[str, Any] = {"at": 0.0, "val": None}


def _coverage() -> dict:
    """Is every board still bringing its usual number of jobs? (Nov 24: Naukri fell from ~390 to ~40 a day when the Apify credit ran low
    and nothing said so; a job the owner applied to by hand was never fetched.) Per source: new jobs in the last 24 h vs the daily average
    of the 48 h before. A source at < 40% of its usual (usual >= 25/day) is flagged. Computed at most every 10 min."""
    now = time.time()
    if _COVER_MEMO["val"] and now - _COVER_MEMO["at"] < 600:
        return _COVER_MEMO["val"]
    from collections import Counter

    recent, before = Counter(), Counter()
    for j in (load_cache_shared() or {}).get("jobs") or []:
        try:
            t = datetime.fromisoformat(str(j.get("first_seen") or "").replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        age = now - t
        if age < 86400:
            recent[j.get("source") or "Other"] += 1
        elif age < 3 * 86400:
            before[j.get("source") or "Other"] += 1
    low = []
    for src, n2 in before.items():
        if src not in cfg.WANTED_SOURCES:  # boards switched off on purpose are not "late"
            continue
        usual = n2 / 2
        if usual >= 25 and recent.get(src, 0) < 0.4 * usual:
            low.append(f"{src}: {recent.get(src, 0)} new jobs in 24 h (usually ~{int(usual)})")
    hint = " · Naukri runs on Apify: check the credit (console.apify.com/billing)" if any(x.startswith("Naukri") for x in low) else ""
    val = {"name": "coverage", "state": "late" if low else "ok",
           "detail": ("Fewer jobs than usual: " + "; ".join(low) + hint) if low else "every board brings its usual number of jobs", "last_ok": None if low else now}
    _COVER_MEMO.update(at=now, val=val)
    return val


@app.get("/api/system")
def system() -> dict:
    return _system()


@app.get("/api/live")
def live() -> dict:
    """Everything the page polls, in ONE request (was three: status, pipeline, auto-apply, plus today every 6 s)."""
    from fresherpilot.apply import autoapply

    return {"status": _status(), "pipeline": pipeline(), "apply": autoapply.status(), "system": _system()}


@app.get("/api/power")
def power_get() -> dict:
    from fresherpilot.core import power

    return power.status()


@app.post("/api/power")
def power_set(body: dict) -> dict:
    """The ON / PAUSE switch of the whole laptop system (top bar). Paused = no reading, no AI check, no applying; the page stays up so
    it can be turned on again. Chrome is never closed."""
    from fresherpilot.core import power

    st = power.set_on(bool(body.get("on")), "turned on by you" if body.get("on") else "paused by you")
    if st["on"]:   # pick up where it stopped: the AI check starts at once if jobs are waiting
        users.thread(_start_checker)
    return st


@app.post("/api/fetch", status_code=202)
def fetch_jobs(hours: str = "latest") -> dict:
    """hours = latest (since the last read) | 1 | 3 | 24 | all (CATCHUP_DAYS back): how far back to read. Jobs already
    fetched are never fetched again.
    Fetch everywhere now: the live boards (LinkedIn round, Indeed, Internshala, Wellfound) start at
    once and save jobs as they find them; the regular fetch covers Naukri, career pages and Telegram."""
    from fresherpilot.core import power

    if not power.is_on():
        raise HTTPException(409, "The system is paused: turn it on first (the switch in the top bar)")
    live_poller.ensure_running(_start_checker, _start_fetch)
    if not cfg.LIVE_AUTO:  # manual mode: first what the cloud found, then every board once
        from fresherpilot.outreach import telegram_bot

        try:
            telegram_bot.cloud_sync(_start_checker)
        except Exception:  # noqa: BLE001 — no cloud / offline: the boards are still read
            pass
        if hours == "all":
            back = float(cfg.CATCHUP_DAYS * 24)
        elif hours == "latest":
            back = None
        else:
            try:
                back = min(max(float(hours), 0.25), cfg.CATCHUP_DAYS * 24)
            except ValueError:
                raise HTTPException(status_code=400, detail="hours must be latest, all or a number") from None
        if not live_poller.run_once(_start_checker, _start_fetch, back):
            raise HTTPException(status_code=409, detail="A fetch is already running")
        return _status()
    live = live_poller.run_now()
    started = _start_fetch()
    if not started and not live:
        raise HTTPException(status_code=409, detail="A fetch is already running")
    return _status()


@app.get("/api/naukri/sweep")
def naukri_sweep_plan() -> dict:
    """Naukri search pages for the extension to read in the user's browser (free Naukri coverage)."""
    from fresherpilot.jobs import apify_jobs

    return apify_jobs.naukri_sweep_plan()


@app.post("/api/pro/ingest")
def pro_ingest(body: dict) -> dict:
    """New messages of the private 'Freshershunt Pro' Telegram channel, read by the extension from the owner's open
    Telegram Web tab. Each message -> jobs (digests are split, lnkd.in links resolved to the real page), merged like
    a live read, then AI-checked and alerted at once (openings like IBM's close within minutes)."""
    from fresherpilot.jobs import apify_jobs, pro_channel

    if "telegram" not in cfg.LIVE_BOARDS:  # Telegram switched off (Nov 25, owner)
        return {"added": 0, "duplicates": 0, "other_city": 0, "off": True}
    messages = [m for m in (body.get("messages") or [])[:80] if isinstance(m, dict)]
    jobs = pro_channel.to_jobs(messages)
    result = apify_jobs.merge_external(jobs, "live") if jobs else {"added": 0, "duplicates": 0, "other_city": 0}
    print(f"[pro channel] {len(messages)} message(s) -> {len(jobs)} job(s): added {result['added']}, "
          f"duplicates {result['duplicates']}, other city {result['other_city']}", flush=True)
    if result["added"]:
        _start_checker()
    return {**result, "messages": len(messages), "jobs": len(jobs)}


@app.post("/api/import_jobs")
def import_jobs(body: dict) -> dict:
    """Jobs the extension read from a job board page; merged like a fetch, then AI-checked."""
    from fresherpilot.jobs import apify_jobs

    kind, items = body.get("kind"), body.get("jobs")
    if kind != "naukri" or not isinstance(items, list):
        raise HTTPException(status_code=400, detail="Expected {kind: 'naukri', jobs: [...]}")
    result = apify_jobs.merge_external([j for j in items[:500] if isinstance(j, dict)], kind)
    locs = sorted({str(j.get("location") or "")[:40] for j in items[:500] if isinstance(j, dict)})[:4]
    print(f"[naukri sweep] read {len(items)}: added {result['added']}, duplicates {result['duplicates']}, "
          f"other city {result['other_city']} | locations e.g. {locs}", flush=True)
    if result["added"]:
        _start_checker()
    return result


@app.post("/api/missed")
def report_missed(body: dict) -> dict:
    """A job the user saw somewhere: did we have it? If not, import it and log the miss."""
    from fresherpilot.jobs import missed

    try:
        result = missed.report(str(body.get("url") or ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result.get("imported"):
        _start_checker()
    return {**result, "by_source": missed.summary()}


@app.get("/api/contacts")
def job_contacts(uid: str, refresh: bool = False) -> dict:
    """People / emails / phones to reach out to for one job (searches the web if not cached)."""
    job = _job_by_uid_fast(uid)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found in the latest fetch")
    if refresh:
        websearch.reset_block()
    result = contacts.get_contacts(job, refresh=refresh)
    result["provider"] = websearch.provider()
    return result


class VisitedRequest(BaseModel):
    uids: list[str]
    visited: bool = True


@app.post("/api/visited")
def set_visited(body: VisitedRequest) -> dict:
    wanted = set(body.uids)
    jobs = _jobs_by_uids(wanted)
    return {"updated": visited.mark(jobs, body.visited)}


# ---------------------------------------------------------------- applying


def _job_by_uid(uid: str) -> dict[str, Any]:
    job = _job_by_uid_fast(uid)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found in the saved list")
    job["employer"] = contacts.resolve_company(job)
    return job


@app.get("/api/profile")
def get_profile() -> dict:
    profile = applicant.load_profile()
    return {"profile": profile, "missing": applicant.missing_fields(profile)}


@app.put("/api/profile")
def put_profile(body: dict) -> dict:
    profile = applicant.save_profile(body.get("profile") or body)
    return {"profile": profile, "missing": applicant.missing_fields(profile)}


def _tailored_for(uid: str, fresh: bool = False) -> dict[str, Any]:
    """Tailored resume of one job (fresherpilot/apply/tailor.py). Raises when the job / AI / render fails."""
    from fresherpilot.apply import tailor

    job = next(iter(_jobs_by_uids({uid})), None)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return tailor.tailor(job, uid, fresh=fresh)


@app.get("/api/resume")
def get_resume(uid: str = "") -> FileResponse:
    """The resume to upload. With a job uid and the tailored-resume switch on: that job's tailored resume
    (same file name), else / on any failure the master resume."""
    path = applicant.resume_path()
    if not path.exists():
        raise HTTPException(status_code=404, detail="Resume file not found")
    if uid:
        from fresherpilot.apply import tailor

        if tailor.is_on():
            try:
                return FileResponse(_tailored_for(uid)["pdf"], media_type="application/pdf", filename=path.name,
                                    headers={"X-FP-Tailored": "1", "Access-Control-Expose-Headers": "X-FP-Tailored"})
            except Exception as exc:  # noqa: BLE001 - the master resume is always a safe fallback
                print(f"[tailor] {uid}: {exc}; uploading the master resume")
    return FileResponse(path, media_type="application/pdf", filename=path.name)


@app.get("/api/cover_letter")
def get_cover_letter(uid: str) -> FileResponse:
    """The job's cover letter (built from its tailored resume facts), for boards that require one. Only with the tailored switch on."""
    from fresherpilot.apply import tailor

    if not tailor.is_on():
        raise HTTPException(status_code=404, detail="Tailored documents are off (Settings > Tailored resume)")
    job = next(iter(_jobs_by_uids({uid})), None)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    try:
        r = tailor.cover_letter(job, uid)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Could not build the cover letter: {exc}")
    return FileResponse(r["pdf"], media_type="application/pdf", filename=r["file_name"],
                        headers={"X-FP-Tailored": "1", "Access-Control-Expose-Headers": "X-FP-Tailored"})


@app.get("/api/resume/tailored")
def get_tailored_resume(uid: str, fresh: bool = False, info: bool = False) -> Any:
    """Preview: the tailored PDF (inline), or with info=true what was chosen (role, terms, summary, matched / missing)."""
    r = _tailored_for(uid, fresh)
    if info:
        return r["info"]
    return FileResponse(r["pdf"], media_type="application/pdf", headers={"Content-Disposition": "inline"})


@app.post("/api/resume/build")
def build_resume(body: dict) -> dict[str, Any]:
    """Build a resume from content parameters (fresherpilot/apply/resume_builder.py docstring lists them; all optional,
    missing = your default resume). The layout is fixed; guard rails refuse invented facts. With "uid" (a job) and no
    content: the AI tailors it for that job. Returns where the PDF was saved + what was changed / refused."""
    from fresherpilot.apply import resume_builder

    content = {k: v for k, v in body.items() if k not in ("company", "job_title", "uid", "fresh")}
    if body.get("uid") and not content:
        r = _tailored_for(str(body["uid"]), bool(body.get("fresh")))
        return {"path": str(r["pdf"]), "url": "/api/resume/file?name=" + Path(r["pdf"]).name, **r["info"]}
    try:
        info = resume_builder.build(body)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Could not build the resume: {exc}")
    return {"path": info["path"], "url": "/api/resume/file?name=" + Path(info["path"]).name, "pages": info["pages"],
            "warnings": info["warnings"], "role": info["data"]["role"], "terms": info["data"]["terms"]}


@app.get("/api/resume/file")
def resume_file(name: str) -> FileResponse:
    """A built resume (users/<id>/resumes/<name>), shown inline."""
    folder = users.path("resumes").resolve()
    path = (folder / name).resolve()
    if path.parent != folder or path.suffix.lower() != ".pdf" or not path.exists():
        raise HTTPException(status_code=404, detail="No such resume")
    return FileResponse(path, media_type="application/pdf", headers={"Content-Disposition": "inline"})


@app.get("/api/me")
def get_me() -> dict[str, Any]:
    """The central file with everything about you (users/<id>/me.json)."""
    from fresherpilot.apply import me as me_file

    return me_file.load() if me_file.exists() else {}


@app.get("/api/resume/tailor")
def get_tailor_switch() -> dict[str, Any]:
    from fresherpilot.apply import tailor

    return {"on": tailor.is_on(), "master": tailor.master_path().exists()}


@app.post("/api/resume/tailor")
def set_tailor_switch(body: dict) -> dict[str, Any]:
    from fresherpilot.apply import tailor

    return {"on": tailor.set_on(bool(body.get("on")))}


class AutofillRequest(BaseModel):
    uid: str = ""
    url: str = ""
    title: str = ""
    page_text: str = ""
    fields: list[dict[str, Any]]


def _recently_opened(url: str, page_text: str, jobs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The job the user opened in the last 3 hours (app link or Telegram button marks it visited) whose company
    shows up in the form page or its web address: company career sites rarely keep the board's link."""
    import re as _re
    from datetime import datetime, timedelta, timezone

    seen = visited.load_all()
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    recent = sorted((j for j in jobs if (visited.visited_at(j, seen) or "") >= cutoff),
                    key=lambda j: visited.visited_at(j, seen) or "", reverse=True)
    hay = _re.sub(r"[^a-z0-9]+", " ", f"{url} {page_text[:20000]}".lower())
    for j in recent:
        words = [w for w in _re.sub(r"[^a-z0-9]+", " ", str(j.get("employer") or j.get("company") or "").lower()).split()
                 if len(w) > 2 and w not in {"pvt", "ltd", "private", "limited", "india", "technologies", "solutions", "the"}]
        # the whole name (first two words) as separate words: "data" or "tech" alone must never pick a job
        if words and len(" ".join(words[:2])) >= 4 and f" {' '.join(words[:2])} " in f" {hay} ":
            return j
    return None


@app.post("/api/autofill")
def autofill(body: AutofillRequest) -> dict:
    """Answers for the fields of an application form (sent by the browser extension)."""
    # Light list (title, url, employer only): the page's job is matched on that, then ONLY that job is cleaned in full.
    light = _light_jobs()
    page = body.title + chr(10) + body.page_text
    hit = next((j for j in light if visited.uid(j) == body.uid), None) if body.uid else None
    hit = hit or applicant.find_job(body.url, page, light)
    if not hit:  # the job opened in the last 3 h: its own id/title key is in the visited store (only those few are cleaned)
        seen = visited.load_all()
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
        recent = [_normalize_job(j["_raw"]) | {"employer": j["employer"]} for j in light
                  if (seen.get(visited.uid(j)) or seen.get(visited._alt(j)) or "") >= cutoff]
        found = _recently_opened(body.url, page, recent)
        hit = next((j for j in light if visited.uid(j) == visited.uid(found)), None) if found else None
    job = None
    if hit:
        job = _normalize_job(hit["_raw"])
        job["employer"] = hit["employer"]
    if job:
        context = applicant.job_header(job) + (job.get("description") or "")[:4000]
    else:
        context = (f"(The exact job is unknown: do NOT state a role or company name unless the page text below says it.)\n"
                   f"Page: {body.title}\n{body.url}\n{body.page_text[:4000]}")
    answers = applicant.autofill(body.fields, context, job)
    try:  # audit trail (local only): what was typed into which question, so wrong answers can be spotted and fixed
        import json as _json
        by_id = {f.get("id"): f for f in body.fields}
        rows = [{"label": str((by_id.get(a.get("id")) or {}).get("label", ""))[:110], "type": (by_id.get(a.get("id")) or {}).get("type"),
                 "value": str(a.get("value", ""))[:160], "source": a.get("source"), "review": bool(a.get("needs_review"))} for a in answers]
        with open(users.path("autofill_audit.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(_json.dumps({"at": datetime.now(timezone.utc).isoformat(), "job": (job or {}).get("title"), "company": (job or {}).get("employer") or (job or {}).get("company"),
                                  "host": body.url.split("/")[2] if "//" in body.url else "", "answers": rows}, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 - never break an application over logging
        pass
    instructions = (llm_filter.cached_verdict(job) or {}).get("apply_instructions") if job else None
    return {
        "answers": answers,
        "job": {"uid": visited.uid(job), "title": job["title"], "company": job.get("employer") or job.get("company"),
                "instructions": instructions} if job else None,
        "missing_profile": applicant.missing_fields(applicant.load_profile()),
        "links": (applicant.load_profile().get("links") or {}),
    }


@app.get("/api/applykit")
def get_apply_kit(uid: str, refresh: bool = False, generate: bool = True) -> dict:
    job = _job_by_uid(uid)
    if not generate and not refresh:
        return {"kit": applicant.cached_kit(job)}
    try:
        return {"kit": applicant.apply_kit(job, refresh=refresh)}
    except llm_filter.DailyLimitReached as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc


class ApplicationRequest(BaseModel):
    uid: str
    status: str | None = "applied"
    note: str | None = None


@app.post("/api/application")
def set_application(body: ApplicationRequest) -> dict:
    if body.status and body.status not in applicant.STATUSES:
        raise HTTPException(status_code=400, detail=f"status must be one of {applicant.STATUSES}")
    job = _job_by_uid(body.uid)
    if body.status:
        visited.mark([job], True)  # applying implies you've seen it
    return {"application": applicant.set_application(body.uid, body.status, body.note)}


# ---------------------------------------------------------------- auto-apply
# The extension does the clicking in the user's own browser; these endpoints are its brain.


class AutoApplyRequest(BaseModel):
    uids: list[str] | None = None  # one job (its Auto-apply button) or None = best matches
    max: int = 0  # 0 = no limit
    sources: list[str] | None = None  # only these platforms (LinkedIn, Naukri, Indeed...); None = all
    pick: list[str] | None = None  # bulk run over exactly these jobs (ticked on the Auto-apply page)
    hours: float | None = None  # only jobs found in the last N hours


@app.post("/api/autoapply")
def start_autoapply(body: AutoApplyRequest) -> dict:
    from fresherpilot.apply import autoapply

    try:
        return autoapply.start(body.uids, body.max, body.sources, body.pick, body.hours)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class AutoApplyUrl(BaseModel):
    url: str


@app.post("/api/autoapply/url")
def autoapply_url(body: AutoApplyUrl) -> dict:
    """Apply to one job link the user (or Claude Code) names: import it, then the extension applies with the app's
    own free AI keys (no AI verdict needed: the user picked it). Returns a short summary."""
    from fresherpilot.apply import autoapply
    from fresherpilot.jobs import missed

    try:
        rep = missed.report(body.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    job = missed.find(body.url, load_cache().get("jobs") or [])
    if not job:
        raise HTTPException(status_code=404, detail=f"Could not read that job link ({rep.get('error') or 'unknown'})")
    uid = f"{job.get('source')}:{job.get('id')}"
    try:
        autoapply.start([uid], 1, None, None, None, [uid])
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"queued": uid, "title": job.get("title"), "company": job.get("company")}


class AutoApplyChoice(BaseModel):
    action: str  # block | unblock (company) ; allow | never (uid)
    company: str = ""
    uid: str = ""


@app.get("/api/autoapply/choices")
def autoapply_choices() -> dict:
    from fresherpilot.apply import autoapply

    return autoapply.choices()


@app.post("/api/autoapply/choices")
def autoapply_set_choice(body: AutoApplyChoice) -> dict:
    from fresherpilot.apply import autoapply

    if body.action not in ("block", "unblock", "allow", "never"):
        raise HTTPException(status_code=400, detail="action must be block, unblock, allow or never")
    return autoapply.set_choice(body.action, body.company, body.uid)


@app.post("/api/autoapply/tag")
def autoapply_tag() -> dict:
    """Find out which LinkedIn jobs are Easy Apply (opens each untagged job's public page once, in the background)."""
    from fresherpilot.apply import autoapply

    return autoapply.start_tagging()


@app.get("/api/autoapply/tag")
def autoapply_tag_status() -> dict:
    from fresherpilot.apply import autoapply

    return autoapply.tag_status()


@app.get("/api/autoapply/preview")
def autoapply_preview() -> dict:
    from fresherpilot.apply import autoapply

    return autoapply.preview_cached()


class LiveSwitch(BaseModel):
    on: bool


@app.post("/api/autoapply/live")
def autoapply_live(body: LiveSwitch) -> dict:
    from fresherpilot.apply import autoapply

    return autoapply.set_live(body.on)


@app.get("/api/autoapply")
def autoapply_status() -> dict:
    from fresherpilot.apply import autoapply

    return autoapply.status()


_REASONS = {
    "closed_posting": "The job is closed or removed", "already_applied": "Already applied", "limit_reached": "Daily limit reached on the board",
    "captcha": "A bot check needs you", "otp_needed": "A verification code is needed", "auth_required": "Sign-in / account needed",
    "needs_human": "A question or file only you can answer", "validation_loop": "The form kept rejecting the answers",
    "too_many_steps": "The form was longer than expected", "stuck_timeout": "The page got stuck", "page_error": "The page crashed or kept reloading", "browser_closed": "Chrome had no window open or the tab was closed",
    "button_not_found": "No Next / Submit button found", "wrong_page": "Landed on the wrong page", "not_eligible": "Not eligible (location / rules)",
    "user_skipped": "You skipped it", "handed_off": "Handed to the company-site runner",
    "unverified": "Not confirmed by the board (not marked applied; checked again later)", "rejected_incomplete": "The board refused it as incomplete",
    "external_redirect": "It is a company-site job (sent to the company's website)",
}


def _failure_rows(limit: int = 40) -> list[dict]:
    d = users.path("failures")
    rows: list[dict] = []
    try:
        dirs = sorted([p for p in Path(d).iterdir() if p.is_dir()], reverse=True)[:limit]
    except OSError:
        return rows
    for p in dirs:
        try:
            m = json.loads((p / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        m["reason"] = _REASONS.get(m.get("code")) or str(m.get("detail") or "")[:140] or "Unknown reason (see the log)"
        m["id"] = p.name
        m["has_shot"] = (p / "page.png").exists()
        rows.append(m)
    return rows


WINDOW_MIN = 20   # minutes a needs-you runner window can still be open (it is kept 15)
NEEDS_MAX_AGE_H = 24   # the window a needs-you run leaves open closes after ~15 min: an older item has nothing waiting behind it (Retry or Dismiss)


def _resolved_after() -> dict[str, str]:
    """uid -> ISO time of the last event that settles a job (applied / skipped / emailed by anyone: the extension, you, the Playwright runner,
    the Telegram button), read from the apply log, plus applications you marked applied. Used to hide "needs you" rows that are done."""
    out: dict[str, str] = {}
    try:
        from fresherpilot.apply import applicant, autoapply

        lines = Path(autoapply._log_path()).read_text(encoding="utf-8").splitlines()[-3000:]
        for ln in lines:
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            # the runner records its own "needs you" / "bot check" outcomes as `skipped` lines: those OPEN an item, they do not settle it
            if e.get("uid") and e.get("event") in ("applied", "emailed") and not re.match(r"\s*needs you", str(e.get("detail") or ""), re.I):
                out[e["uid"]] = max(out.get(e["uid"], ""), str(e.get("at") or ""))
        for uid, a in (applicant.applications() or {}).items():
            if (a or {}).get("status") in ("applied", "interview", "offer", "rejected"):
                out[uid] = "9999"   # applied by any route: nothing is waiting any more
    except Exception:  # noqa: BLE001
        pass
    return out


def _dismissed() -> dict[str, str]:
    """uid -> when you dismissed it (UTC ISO). A newer attempt of the same job is shown again."""
    try:
        d = json.loads(Path(users.path("needs_dismissed.json")).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {u: "9999" for u in d}
    except (OSError, ValueError):
        return {}


def _utc(naive_local_iso: str) -> str:
    """failures/meta.json stores local naive time; the apply log stores UTC: compare in UTC."""
    from datetime import datetime, timezone

    try:
        return datetime.fromisoformat(naive_local_iso).astimezone(timezone.utc).isoformat()
    except ValueError:
        return ""


def _latest_per_job(rows: list[dict]) -> list[dict]:
    """Newest attempt per job only (rows come newest first). Earlier attempts of the same job are history, not open items."""
    seen: set[str] = set()
    out = []
    for r in rows:
        u = r.get("uid") or r.get("id")
        if u in seen:
            continue
        seen.add(u)
        out.append(r)
    return out


def _job_label(uid: str, row: dict) -> tuple[str, str]:
    """Readable title / company for a row (older rows only stored the uid)."""
    t, c = row.get("title"), row.get("company")
    if not t:
        try:
            from fresherpilot.apply import autoapply

            known = autoapply.STATE["titles"].get(uid) or {}
            t, c = known.get("title"), c or known.get("company")
        except Exception:  # noqa: BLE001
            pass
    if not t:
        try:
            j = (_jobs_by_uids({uid}) or [None])[0]
            if j:
                t, c = j.get("title"), c or j.get("employer") or j.get("company")
        except Exception:  # noqa: BLE001
            pass
    return (t or (uid or "").split(":")[-1][:60]), (c or "")


@app.get("/api/today")
def today() -> dict:
    """One call for the Today screen: what needs the owner, what is running, what failed (with reasons), health.
    An item is open only while it is the job's LATEST attempt and nothing settled it since (applied / skipped / marked applied / dismissed)."""
    from datetime import datetime, timedelta

    from fresherpilot.apply import autoapply, failures

    st = autoapply.status()
    site = st.get("site") or {}
    rows = _latest_per_job(_failure_rows())
    settled, dismissed = _resolved_after(), _dismissed()
    busy = {(site.get("current") or {}).get("uid")} | {q.get("uid") for q in site.get("queue") or []}
    cutoff = (datetime.now() - timedelta(hours=NEEDS_MAX_AGE_H)).isoformat(timespec="seconds")

    def open_item(r: dict) -> bool:
        u = r.get("uid") or ""
        at = str(r.get("at") or "")
        if not u or u.startswith("test:") or u in busy or at < cutoff:
            return False
        at_utc = _utc(at)
        if dismissed.get(u, "") >= at_utc and u in dismissed:
            return False
        done_at = settled.get(u, "")
        return not (done_at and done_at >= at_utc)   # settled AFTER this attempt (or marked applied: "9999")

    needs = [{"uid": p.get("uid"), "title": p.get("title"), "company": p.get("company"), "why": p.get("reason") or p.get("why") or "Waiting for you",
              "kind": "board"} for p in (st.get("parked") or [])]
    seen_uid = {n["uid"] for n in needs}
    def waiting_now(r: dict) -> bool:
        """Needs-you means a runner window is OPEN and waiting for you. The runner keeps it ~15 min (then closes it), and ends it as soon as you
        close it, so a row stops being "waiting" when its window is gone (meta `ended`) or after WINDOW_MIN minutes if no end was recorded."""
        if r.get("status") not in ("needs_you", "blocked") or r.get("ended"):
            return False
        try:
            from datetime import datetime as _dt

            return (_dt.now() - _dt.fromisoformat(str(r.get("at")))).total_seconds() < WINDOW_MIN * 60
        except ValueError:
            return False

    for r in rows:
        if waiting_now(r) and r.get("uid") not in seen_uid and r.get("code") not in failures.TERMINAL and open_item(r):
            t, c = _job_label(r["uid"], r)
            needs.append({"uid": r.get("uid"), "title": t, "company": c, "why": r["reason"], "detail": r.get("detail", "")[:160],
                          "kind": "site", "url": r.get("url"), "at": r.get("at")})
            seen_uid.add(r.get("uid"))
    failed = []
    for r in rows:
        if r.get("uid") in seen_uid or r.get("code") in failures.TERMINAL or not open_item(r):
            continue
        if re.search(r"^DRY RUN", str(r.get("detail") or "")):   # a deliberate stop before Submit is a result, not a failure
            continue
        r = {**r}
        r["title"], r["company"] = _job_label(r["uid"], r)
        failed.append(r)
    failed = failed[:15]
    ext_s = st.get("ext_seen_s")
    return {
        "needs_you": needs,
        "running": {"board": st.get("current"), "board_on": bool(st.get("running")), "site": site.get("current"), "site_queue": site.get("queued", 0)},
        "failed": failed,
        "health": {"extension_silent_s": ext_s, "extension_ok": ext_s is None or ext_s < 600, "autoapply_running": bool(st.get("running"))},
        "counts": {"applied": st.get("applied", 0), "failed": st.get("failed", 0), "site_applied": site.get("applied", 0)},
    }


class DismissRequest(BaseModel):
    uid: str


@app.post("/api/failures/dismiss")
def failure_dismiss(body: DismissRequest) -> dict:
    """"Done / not needed" on a Needs-you or Failed row: it stays out of the list (a NEW attempt of the same job brings it back)."""
    from datetime import datetime, timezone

    d = _dismissed()
    d[body.uid] = datetime.now(timezone.utc).isoformat()
    users.write_atomic(Path(users.path("needs_dismissed.json")), json.dumps(d))
    return {"ok": True}


class RetryRequest(BaseModel):
    uid: str
    url: str | None = None


@app.post("/api/failures/retry")
def failure_retry(body: RetryRequest) -> dict:
    from fresherpilot.apply import site_apply

    url = body.url
    if not url:
        url = next((r.get("url") for r in _failure_rows(200) if r.get("uid") == body.uid and r.get("url")), None)
    if not url:
        raise HTTPException(status_code=404, detail="no link saved for this job: open it from the Jobs list")
    res = site_apply.enqueue({"uid": body.uid, "title": body.uid, "company": "retry"}, url, why="retry", manual=True)
    return {"result": res}


class SiteAnswer(BaseModel):
    uid: str
    answers: dict[str, str] = {}
    cmd: str = "continue"


@app.post("/api/site/answer")
def site_answer(body: SiteAnswer) -> dict:
    """Give a waiting company-site run its answer / code (same file the run polls: site_cmd/<uid>.json)."""
    d = Path(users.path("site_cmd"))
    d.mkdir(parents=True, exist_ok=True)
    f = d / (body.uid.replace(":", "_") + ".json")
    f.write_text(json.dumps({"answers": body.answers, "cmd": body.cmd}, ensure_ascii=False), encoding="utf-8")
    return {"ok": True}


@app.get("/api/failures/shot")
def failure_shot(id: str):
    p = Path(users.path("failures")) / re.sub(r"[^A-Za-z0-9_-]", "", id) / "page.png"
    if not p.exists():
        raise HTTPException(status_code=404, detail="no screenshot")
    return FileResponse(p, media_type="image/png")


@app.get("/api/extension/version")
def extension_version() -> dict:
    """The version of the extension files in this project (the page compares it with the one running in Chrome)."""
    import json as _json

    try:
        return {"version": _json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8")).get("version")}
    except (OSError, ValueError):
        return {"version": None}


@app.get("/api/autoapply/pending")
def autoapply_pending(wait: float = 0) -> dict:
    """The extension pulls a started run it has not got yet, so Start works without a page. With ?wait=N the request is
    held up to N s (max 25) until a run is pending: the extension keeps one such request open, so a run starts at once
    instead of after the next 30 s alarm (Nov 18: ~25-30 s of every job was waiting for that alarm)."""
    import time as _time

    from fresherpilot.apply import autoapply

    end = _time.time() + max(0.0, min(float(wait), 25.0))
    while True:
        got = autoapply.take_pending()
        if got or _time.time() >= end:
            return {"start": got}
        _time.sleep(0.25)


@app.post("/api/autoapply/vision")
def autoapply_vision(body: dict) -> dict:
    """EYES: a marked screenshot of a stuck application -> ONE checked action on a box (fresherpilot/apply/eyes.py)."""
    from fresherpilot.apply import autoapply, eyes

    try:
        out = eyes.decide(body)
    except Exception as exc:  # noqa: BLE001
        out = {"action": "none", "why": f"vision error: {str(exc)[:120]}"}
    try:   # same step log as decide(), so the audit sees what the eyes did
        job = body.get("job") or {}
        with users.path("autoapply_steps.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(), "uid": job.get("uid"), "url": str((body.get("page") or {}).get("url") or "")[:200],
                                "action": "vision:" + str(out.get("action")), "key": str(out.get("box") or ""),
                                "reason": f"{out.get('why', '')} | {out.get('question', '')} | {out.get('model', '')}"[:200],
                                "items": len(body.get("marks") or []), "s": out.get("s", 0), "why_stuck": str(body.get("why") or "")[:160]}, ensure_ascii=False) + "\n")
        with autoapply._lock:
            autoapply.STATE.setdefault("steps", []).append({"at": datetime.now(timezone.utc).isoformat(), "uid": job.get("uid"), "who": "browser",
                                                            "text": f"Looked at the page: {out.get('action')} {out.get('why', '')}"[:140]})
    except Exception:  # noqa: BLE001
        pass
    return out


@app.post("/api/autoapply/decide")
def autoapply_decide(body: dict) -> dict:
    from fresherpilot.apply import autoapply

    try:
        return autoapply.decide(body)
    except llm_filter.DailyLimitReached as exc:
        return {"action": "needs_user", "key": "", "reason": f"AI quota used up for today: {exc}"}
    except Exception as exc:  # noqa: BLE001 - a bug on one page must not fail the job with a bare "app error 500" and no trace (Nov 23: Indeed, PRISMA GARMENTS)
        import traceback

        try:
            with open(ROOT / "logs" / "decide_errors.log", "a", encoding="utf-8") as fh:
                fh.write(f"--- {datetime.now().isoformat(timespec='seconds')} {str((body.get('job') or {}).get('uid'))} {str(body.get('snapshot', {}).get('url') if isinstance(body.get('snapshot'), dict) else '')[:120]}\n{traceback.format_exc()}\n")
        except Exception:  # noqa: BLE001
            pass
        return {"action": "skip", "key": "", "reason": f"internal error while reading this page ({type(exc).__name__}: {str(exc)[:80]}); see logs/decide_errors.log"}


class AutoApplyEvent(BaseModel):
    event: str
    uid: str | None = None
    detail: str = ""
    waiting: dict[str, Any] | None = None
    run: str | None = None  # the extension's run id (events of an older run are ignored)


@app.post("/api/autoapply/event")
def autoapply_event(body: AutoApplyEvent) -> dict:
    from fresherpilot.apply import autoapply

    return autoapply.report(body.event, body.uid, body.detail, body.waiting, body.run)


@app.post("/api/autoapply/reset")
def autoapply_reset() -> dict:
    from fresherpilot.apply import autoapply

    return autoapply.reset()


class AutoApplyCommand(BaseModel):
    action: str  # continue | skip | stop (run) ; continue | skip | open (one set-aside job, with uid)
    uid: str | None = None


@app.post("/api/autoapply/command")
def autoapply_command(body: AutoApplyCommand) -> dict:
    from fresherpilot.apply import autoapply

    if body.action not in ("continue", "skip", "stop", "open", "applied", "pause", "resume"):
        raise HTTPException(status_code=400, detail="action must be continue, skip, stop, open, applied, pause or resume")
    autoapply.command(body.action, body.uid)
    return {"ok": True}


@app.get("/api/autoapply/command")
def autoapply_take_command(uid: str | None = None, run: str | None = None, accept: str | None = None) -> dict:
    from fresherpilot.apply import autoapply

    return {"command": autoapply.take_command(uid, run, [a for a in (accept or "").split(",") if a] or None)}


# ---------------------------------------------------------------- dashboard + outreach


@app.get("/api/dashboard")
def get_dashboard() -> dict:
    key = _pack_key(("dash", datetime.now().astimezone().date().isoformat()))
    hit = _DASH_MEMO.get("v")
    if hit and hit[0] == key and time.time() - hit[2] < 120:
        return hit[1]
    result = dashboard.build(_cached_jobs_full(True).get("jobs") or [])
    _DASH_MEMO["v"] = (key, result, time.time())
    return result


_DASH_MEMO: dict = {}


@app.get("/api/outreach")
def outreach_preview(uid: str) -> dict:
    """Draft + recipients for one job (uses the saved contacts search; searches if there is none)."""
    job = _job_by_uid(uid)
    return outreach.preview(job, contacts.get_contacts(job))


@app.put("/api/outreach/settings")
def outreach_settings(body: dict) -> dict:
    return outreach.save_settings(body)


class OutreachSend(BaseModel):
    uid: str
    emails: list[dict[str, str]] = []
    phones: list[dict[str, str]] = []
    email_subject: str | None = None
    email_body: str | None = None
    whatsapp_body: str | None = None
    save_template: bool = True
    show_draft: bool | None = None


@app.post("/api/outreach/send")
def outreach_send(body: OutreachSend) -> dict:
    """Send the emails now; return the WhatsApp messages for the extension to send."""
    job = _job_by_uid(body.uid)
    s = outreach.settings()
    changes = {k: v for k, v in {"email_subject": body.email_subject, "email_body": body.email_body,
                                 "whatsapp_body": body.whatsapp_body, "show_draft": body.show_draft}.items()
               if v is not None}
    if body.save_template and changes:
        s = outreach.save_settings(changes)
    else:
        s = {**s, **changes}
    result: dict[str, Any] = {"emails": [], "whatsapp": [], "errors": [], "whatsapp_gap": outreach.WHATSAPP_GAP}
    if body.emails:
        try:
            result["emails"] = outreach.send_emails(job, body.uid, body.emails, s["email_subject"], s["email_body"],
                                                    s.get("attach_resume", True))
        except Exception as exc:  # noqa: BLE001 — shown to the user
            msg = str(exc)
            if "Username and Password not accepted" in msg or "535" in msg:
                msg = "Gmail rejected the app password. Create a new one at myaccount.google.com/apppasswords."
            result["errors"].append(f"Email: {msg}")
    if body.phones:
        try:
            result["whatsapp"] = outreach.whatsapp_jobs(job, body.uid, body.phones, s["whatsapp_body"])
        except RuntimeError as exc:
            result["errors"].append(f"WhatsApp: {exc}")
    if result["emails"] or result["whatsapp"]:
        visited.mark([job], True)
    return result


class OutreachEvent(BaseModel):
    uid: str
    channel: str = "whatsapp"
    to: str
    ok: bool
    error: str = ""


@app.post("/api/outreach/event")
def outreach_event(body: OutreachEvent) -> dict:
    """Result of one WhatsApp message, reported by the extension."""
    job = (_job_by_uid_fast(body.uid) or {})
    return outreach.record(body.uid, body.channel, body.to, body.ok, body.error,
                           contacts.resolve_company(job) if job else "", job.get("title", ""))


@app.get("/api/outreach/job")
def outreach_job(uid: str) -> dict:
    return {"sent": [e for e in outreach.log() if e["uid"] == uid], "counts": outreach.for_job(uid)}


_UNCHECKED_MEMO: dict[str, tuple[tuple, int]] = {}
_READY_MEMO: dict[str, tuple[tuple, tuple]] = {}


def _unchecked_count() -> int:
    """Jobs the AI has not rated yet (cached while the files are unchanged: counting costs ~1 s for 12k jobs)."""
    uid = users.current() or ""
    key = _pack_key()
    memo = _UNCHECKED_MEMO.get(uid)
    if memo and memo[0] == key:
        return memo[1]
    n = len(_unrated_jobs())
    _UNCHECKED_MEMO[uid] = (key, n)
    return n


def _ai_consumer() -> None:
    """The AI check as its own worker (a queue consumer): whenever jobs are waiting and it is idle, it starts. Before,
    the check started only after a fetch finished or when the page asked for the job list, so a fetch could sit with
    unrated jobs for minutes and each stage waited for the others."""
    from fresherpilot.core import power

    ticks = 0
    while True:
        ticks += 1
        if not power.is_on():
            power.wait_on(60)
            continue
        try:
            chk = _T()["check"]
            if not chk["running"] and time.time() >= chk.get("paused_until", 0) and (_unchecked_count() > 0 or ticks % 30 == 0):
                _start_checker()  # every 10 min even when nothing is waiting: re-opens stale free rejects after a rule change
            from fresherpilot.apply import autoapply

            autoapply.watchdog()  # a run nobody picked up / a silent extension must not show "running" forever
        except Exception:  # noqa: BLE001 — never let the worker die
            traceback.print_exc()
        time.sleep(20)


_COUNTING: set[str] = set()


def _stage_counts() -> tuple[int | None, int | None]:
    """(unrated jobs, jobs ready to auto-apply) for the pipeline strip. Counting is slow right after a start (~10 s for
    12k jobs), so a miss starts it in the background and answers (None, None); the next poll has the numbers."""
    uid = users.current() or ""
    key = _pack_key(("counts", _mt("autoapply_prefs.json"), _mt("autoapply_log.jsonl")))
    memo = _READY_MEMO.get(uid)
    if memo and memo[0] == key:
        return memo[1]
    if uid not in _COUNTING:
        _COUNTING.add(uid)

        def work() -> None:
            try:
                from fresherpilot.apply import autoapply

                waiting = _unchecked_count()
                try:
                    ready = len(autoapply.eligible_jobs())
                except Exception:  # noqa: BLE001
                    ready = None
                _READY_MEMO[uid] = (key, (waiting, ready))
            finally:
                _COUNTING.discard(uid)

        users.thread(work)
    return (memo[1] if memo else (None, None))  # the previous numbers are fine for a moment


@app.get("/api/pipeline")
def pipeline() -> dict:
    """The three stages side by side, each with its own queue (they run independently):
    1 reading boards -> 2 AI rating (queue = unrated jobs) -> 3 auto-apply (queue = approved jobs not applied yet)."""
    from fresherpilot.apply import autoapply

    st = _status()
    aa = autoapply.status()
    chk = st["check"]
    waiting, ready = _stage_counts()  # None while the first count is still running (never blocks this request)
    live = st["live"] or {}
    return {
        "read": {"busy": bool(live.get("busy") or st["fetch"]["running"]), "boards": live.get("boards") or {},
                 "manual": live.get("manual")},
        "rate": {"running": chk["running"], "waiting": waiting, "stage": chk.get("stage"), "done": chk.get("done"),
                 "total": chk.get("total"), "paused_until": chk.get("paused_until") or 0, "error": chk.get("error")},
        "apply": {"running": aa["running"], "ready": ready, "queued": max(0, (aa.get("total") or 0) - (aa.get("index") or 0)),
                  "applied": aa.get("applied"), "skipped": aa.get("skipped"), "failed": aa.get("failed"),
                  "waiting_for_you": len(aa.get("parked") or []) + (1 if aa.get("waiting") else 0),
                  "extension_seen_s": aa.get("ext_seen_s")},
    }


@app.on_event("startup")
def _autostart() -> None:
    """Local mode: start the owner's job readers and AI check with the server, so jobs keep coming
    without opening the page (after a restart / reboot too). Needs one earlier sign-in on this PC."""
    if cfg.LIVE_AUTO:
        _keep_awake()  # manual mode: the PC may sleep; the cloud + GitHub reader read 24/7
    if not users.local_mode():
        return

    def start() -> None:
        try:
            uid = users.session_user(users.local_token())
        except Exception:  # noqa: BLE001
            uid = None
        if not uid:
            print("Open http://localhost:8000 once to start the job readers.")
            return
        users.set_current(uid)
        from fresherpilot.core import power
        from fresherpilot.apply import autoapply as _aa

        power.on_change(lambda on: None if on else _aa.pause_runs())   # pausing ends a running auto-apply batch (Chrome stays open)
        if not power.is_on():
            print("[power] the system was left PAUSED: turn it on from the page (top bar) to read, check and apply", flush=True)
        live_poller.ensure_running(_start_checker, _start_fetch)
        _start_checker()
        users.thread(_ai_consumer)  # independent AI stage (see _ai_consumer)
        users.thread(_archive_loop)  # old jobs -> users/<id>/archive (cold storage), every 6 h
        users.thread(__import__("fresherpilot.apply.autoapply", fromlist=["x"]).live_loop)  # new Easy Apply jobs -> applied at once
        users.thread(lambda: _warm_jobs())  # warm the packed job list so the first page load is not a 9 s wait
        users.thread(lambda: (time.sleep(25), __import__('fresherpilot.apply.autoapply', fromlist=['x']).preview_cached()))  # and the Auto-apply job list
        from fresherpilot.apply import site_apply

        if site_apply.start_mailwatch():  # verification codes from your Gmail -> Telegram (+ the apply runner's inbox)
            print("[mail watcher] forwarding verification-code emails to Telegram", flush=True)

    threading.Thread(target=start, daemon=True).start()


def _keep_awake() -> None:
    """Windows: don't let the PC go to sleep while the app runs (the screen may still turn off).
    FP_KEEP_AWAKE=0 turns this off."""
    if os.name != "nt" or os.getenv("FP_KEEP_AWAKE", "1") == "0":
        return
    try:
        import ctypes

        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001

        def hold() -> None:  # the flag belongs to the thread that set it: keep that thread alive
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            while True:
                time.sleep(3600)

        threading.Thread(target=hold, daemon=True).start()
    except Exception:  # noqa: BLE001
        pass


def run() -> None:
    import uvicorn

    # 127.0.0.1 only: the internet reaches the app through Cloudflare Tunnel, never directly.
    host, port = os.getenv("FP_HOST", "127.0.0.1"), int(os.getenv("FP_PORT", "8000"))
    print(f"FresherPilot running at http://localhost:{port}  (Ctrl+C to stop)")
    config = uvicorn.Config(app, host=host, port=port, proxy_headers=True, forwarded_allow_ips="127.0.0.1")
    server = uvicorn.Server(config)
    if host == "127.0.0.1":
        # Windows resolves "localhost" to ::1 first. Listening on IPv4 only made EVERY request from the browser /
        # extension wait ~2 s for the IPv6 attempt to fail (measured Nov 6 2026: /api/health 2.04 s vs 0.00 s on
        # 127.0.0.1). Listen on both loopback addresses (still local only).
        import socket

        socks = []
        for family, addr in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            try:
                sock = socket.socket(family, socket.SOCK_STREAM)
                sock.bind((addr, port))
                socks.append(sock)
            except OSError:
                if family == socket.AF_INET:
                    print(f"\nFresherPilot is already running (port {port} is in use).\n"
                          f"Open http://localhost:{port} in your browser. To restart it, close the other FresherPilot window first.")
                    return
        server.run(sockets=socks)
    else:
        server.run()


if __name__ == "__main__":
    run()
