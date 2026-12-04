"""Pipeline B, all on this laptop: jobs whose apply page is a company / ATS site (not a job board) are filled by
Playwright in a real Chrome window (`scripts/apply_site.py`, one job at a time). No cloud runner.

Where jobs come from:
  * `autoapply.start()` sends approved jobs whose own link is a company / ATS page here instead of to the extension;
  * an extension attempt that LANDS on a company page (LinkedIn / Naukri "apply on company site") is handed over
    (`autoapply.handoff_to_site`).

Submit policy: Greenhouse / Lever / Ashby (`route.READY_ATS`, verified by dry runs on real forms) are submitted for
real; every other portal is filled and the window is left open for you to check and press Submit (`needs_you`)."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
_lock = threading.Lock()
QUEUE: list[dict[str, Any]] = []
SEEN: dict[str, float] = {}          # uid -> when it was queued (never twice within a day)
STEPS: list[dict[str, Any]] = []   # live lines of the running company-site job
STATE: dict[str, Any] = {"running": False, "current": None, "done": 0, "applied": 0, "needs_you": 0, "failed": 0}
_worker: threading.Thread | None = None
_proc: subprocess.Popen | None = None   # the running company-site job (so Stop can kill it)
_cancel = False
_IDLE_MINUTES = 5                    # no output from the runner for this long = it is hung
_MAX_MINUTES = 25                    # hard cap per job (Nov 26: 12 killed real multi-page Workday runs that were still making progress, e.g. Amadeus;
                                     # circling pages are ended earlier by the engine's own no-progress watchdog: same page 14 looks / 4 min). Older note: (owner, Nov 23: fast. A real Workday run takes 2-8 min; one going in circles (Oracle 'Languages' step, 25 min) is ended and the next job starts; a waiting window is left alone)


def live_for(ats: str) -> bool:
    """Press the final Submit on every portal by default (Nov 20: with "verified" only, Workday/Zoho/Taleo... always stopped at "needs you" = ~0 applications).
    "verified" limits it to Greenhouse/Lever/Ashby, "never" = fill only."""
    from fresherpilot.apply import autoapply, route

    prefs = autoapply.load_prefs()
    mode = str(prefs.get("site_submit", "all"))   # all (default: the engine only reports "applied" when the page confirms it) | verified (Greenhouse/Lever/Ashby only) | never
    return mode == "all" or (mode == "verified" and ats in route.READY_ATS)


DAILY_CAP_DEFAULT = 0   # 0 = no cap (owner, Nov 23). Each application costs ~35-50k AI tokens (measured Nov 18): set pref site_daily_cap in autoapply_prefs to bring a cap back


def _within_daily_cap(uid: str) -> bool:
    """At most `site_daily_cap` (autoapply_prefs, default 25) NEW company-site jobs per calendar day (IST); counted when queued."""
    from fresherpilot.apply import autoapply
    from fresherpilot.core import users

    try:
        cap = int(autoapply.load_prefs().get("site_daily_cap", DAILY_CAP_DEFAULT))
    except (TypeError, ValueError):
        cap = DAILY_CAP_DEFAULT
    if cap <= 0:
        return True   # 0 = no cap
    path = users.path("site_budget.json")
    today = datetime.now(timezone.utc).astimezone(timezone(__import__("datetime").timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        data = {}
    if data.get("day") != today:
        data = {"day": today, "uids": []}
    if uid in data["uids"]:
        return True
    if len(data["uids"]) >= cap:
        return False
    data["uids"].append(uid)
    try:
        users.write_atomic(Path(path), json.dumps(data))
    except Exception:  # noqa: BLE001
        pass
    return True


def enqueue(job: dict[str, Any], url: str, why: str = "", manual: bool = False) -> str:
    """Queue one job for the local Playwright runner. Returns queued | exists | capped | skipped.
    `manual` = you picked this job yourself: the daily cap and the 24 h "already queued" rule do not apply."""
    from fresherpilot.apply import route
    from fresherpilot.core import users

    uid = str(job.get("uid") or f"{job.get('source')}:{job.get('id')}")
    now = time.time()
    title = str(job.get("title") or "")
    company = str(job.get("employer") or job.get("company") or "").strip()
    # Not one real opening (Nov 18: each tied a window for up to 12 minutes): a Telegram digest post ("HIRING DRIVE", "MEGA HIRING", "8 Openings",
    # emoji headlines) or a post with no company
    if not company or company.lower() in ("unknown", "n/a", "na") or re.search(r"hiring (drive|2026|2027)|mega hiring|\d+ openings?|openings!|walk-?in|[🚀🚨🔥📢]", title, re.I):
        return "skipped"
    if not manual:
        from fresherpilot.apply import attempts

        if not attempts.allowed(uid)[0]:   # saved on disk: survives app restarts (SEEN below does not)
            return "skipped"
    if not _within_daily_cap(uid) and not manual:
        return "capped"
    key = "k:" + re.sub(r"[^a-z0-9]+", " ", (company + " " + re.sub(r"\|.*$", "", title)).lower()).strip()   # the same posting from two feeds
    # the same posting under another spelling of the company ("0080 Signify-CLS" via freehire vs "Signify", Nov 24) or the same apply link
    words = [w for w in re.findall(r"[a-z]{3,}", company.lower()) if w not in ("ltd", "pvt", "private", "limited", "inc", "llc", "the", "india", "global", "technologies", "solutions", "services", "group", "corp", "company")]
    key2 = "c:" + (max(words, key=len) if words else "") + "|" + re.sub(r"[^a-z0-9]+", " ", re.sub(r"\|.*$", "", title).lower()).strip()
    key3 = "u:" + route.normalize_url(url).lower()
    with _lock:
        if not manual and any(now - SEEN.get(k, 0) < 24 * 3600 for k in (uid, key, key2, key3)):
            return "exists"
        for k in (uid, key, key2, key3):
            SEEN[k] = now
        QUEUE.append({"uid": uid, "url": route.normalize_url(url), "title": job.get("title") or "",
                      "company": job.get("employer") or job.get("company") or "", "ats": route.ats_of(url), "why": why})
        global _worker
        if not (_worker and _worker.is_alive()):
            _worker = users.thread(_work)
    return "queued"


def stop_all() -> int:
    """Stop button: empty the queue and kill the running company-site job (and its Chrome window). Returns how many were dropped."""
    global _cancel
    with _lock:
        n = len(QUEUE) + (1 if STATE.get("running") else 0)
        QUEUE.clear()
        _cancel = True
        proc = _proc
    if proc and proc.poll() is None:
        try:
            if sys.platform == "win32":   # the runner AND the Chrome window it opened
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=15)
            else:
                proc.kill()
        except Exception:  # noqa: BLE001
            pass
    return n


def status() -> dict[str, Any]:
    with _lock:
        return {**STATE, "steps": STEPS[-25:], "queued": len(QUEUE), "queue": [{k: q[k] for k in ("uid", "title", "company", "ats")} for q in QUEUE[:20]]}


def _host(url: str) -> str:
    from urllib.parse import urlparse
    return (urlparse(url).hostname or "").lower()


def _signin_spent(url: str) -> bool:
    """True when applybot's ledger (users/<id>/site_ledger.json) shows today's sign-in budget for the job's portal host is used up."""
    import json as _json
    from fresherpilot.core import users

    host = _host(url)
    try:
        rows = _json.loads(users.path("site_ledger.json").read_text(encoding="utf-8"))
        from applybot import brain
        now = time.time()
        return host != "" and sum(1 for t in rows.get(f"{host}|signin", []) if now - t < 86400) >= brain.LEDGER_CAPS.get("signin", 2)
    except Exception:  # noqa: BLE001
        return False


def _wait_for_easy_apply() -> None:
    """One application at a time (owner, Dec 4: "make sure it is one by one"). The extension runs its whole Easy Apply queue by itself, so a
    company-site job waits until that run is over (or being started: start() queues site jobs BEFORE it marks the run as running, Dec 4
    both ran at once). The extension's own watchdog ends a run that went silent, so this cannot wait forever; 3 h is a last-resort cap."""
    from fresherpilot.apply import autoapply

    time.sleep(3)   # start() is still setting its run up
    t0 = time.time()
    while time.time() - t0 < 3 * 3600:
        st = autoapply.STATE
        if not (st.get("running") or st.get("starting")):
            return
        with _lock:
            STATE.update(running=False, current=None, note="waiting: the Easy Apply run goes first (one application at a time)")
        time.sleep(5)


def _work() -> None:
    from fresherpilot.core import power

    while True:
        if not power.is_on():   # paused: the queue keeps its jobs and the next one starts when the system is turned on again
            with _lock:
                STATE.update(running=False, current=None)
            power.wait_on()
        _wait_for_easy_apply()
        with _lock:
            if not QUEUE:
                STATE.update(running=False, current=None)
                return
            item = QUEUE.pop(0)
            STEPS.clear()
            STATE.update(running=True, current={k: item[k] for k in ("uid", "title", "company", "ats")})
        global _cancel
        with _lock:
            _cancel = False
        if _signin_spent(item.get("url", "")):
            # this portal's sign-in budget for today is gone (an earlier job failed to log in): opening the job now can only stop at the same
            # wall and charge nothing new; it comes back tomorrow (attempts: signin_budget)
            _finish(item, "needs_you", f"{_host(item.get('url', ''))}: today's sign-in budget is used up: not trying again before tomorrow")
            continue
        try:
            status_, detail = _run_one(item)
        except Exception as exc:  # noqa: BLE001 — one job never stops the queue
            status_, detail = "failed", f"runner error: {str(exc)[:160]}"
        if _cancel:   # you pressed Stop: not a failure, nothing is logged against the job
            with _lock:
                SEEN.pop(item["uid"], None)
                STATE.update(running=False, current=None)
            return
        _finish(item, status_, detail)
        with _lock:
            STATE["done"] += 1
        time.sleep(0.3)


def _close_lingering() -> None:
    """Close every runner window still open from an earlier job (a "needs you" window stays open 15 min). Dec 4: a parked NTT DATA Workday
    window held the runner's Chrome profile, so the NEXT job ran in a temporary profile without the saved portal logins, and the parked
    window sat on a wrong page. The earlier job's result is already recorded; its window must not block the next one."""
    import os
    me = os.getpid()
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -match 'scripts.apply_site' } | "
                              "ForEach-Object { $_.ProcessId }"], capture_output=True, text=True, timeout=30).stdout
        for pid in [int(x) for x in out.split() if x.strip().isdigit()]:
            if pid != me:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=15)
                print(f"[site] closed a runner window left open by an earlier job (pid {pid})")
    except Exception as exc:  # noqa: BLE001
        print(f"[site] could not close earlier runner windows: {exc}")


def _run_one(item: dict[str, Any]) -> tuple[str, str]:
    if sys.platform == "win32":
        _close_lingering()
    live = live_for(item["ats"])
    cmd = [sys.executable, "-u", "-m", "scripts.apply_site", "--url", item["url"], "--title", item["title"],
           "--company", item["company"], "--uid", item["uid"]] + (["--live"] if live else [])
    try:   # the job's tailored resume (switch on), same file name as the master; '' = the master
        from fresherpilot.apply import tailor
        from fresherpilot.server import _jobs_by_uids

        job = next(iter(_jobs_by_uids({item["uid"]})), None)
        tailored = tailor.upload_copy(job, item["uid"]) if job else ""
        if tailored:
            cmd += ["--resume", tailored]
    except Exception as exc:  # noqa: BLE001
        print(f"[tailor] {item.get('uid')}: {exc}")
    proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace", env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
    global _proc
    _proc = proc
    result: dict[str, Any] | None = None
    got = threading.Event()
    end = time.time() + _MAX_MINUTES * 60
    last_out = [time.time()]

    # Every runner line also goes to logs/site_runs/<uid>.log (Nov 27: Kyndryl "went silent for 5 min" and nothing showed where: the lines
    # lived only in memory and the console was not saved). Old files are trimmed by core/retention.
    log_dir = ROOT / "logs" / "site_runs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        run_log = open(log_dir / (re.sub(r"[^\w.-]+", "_", str(item.get("uid") or "job"))[:80] + ".log"), "a", encoding="utf-8")
        run_log.write(f"\n===== {datetime.now().isoformat(timespec='seconds')} {item.get('company')} | {item.get('title')} | {item.get('url')}\n")
    except OSError:
        run_log = None

    def read() -> None:
        nonlocal result
        for line in proc.stdout or []:
            last_out[0] = time.time()
            if run_log:
                try:
                    run_log.write(time.strftime("%H:%M:%S ") + line if line.endswith("\n") else time.strftime("%H:%M:%S ") + line + "\n")
                    run_log.flush()
                except (OSError, ValueError):
                    pass
            if not line.startswith("RESULT "):   # the runner's own progress lines, shown live on the Auto-apply page
                txt = re.sub(r"^\s*\d+s\s*", "", line.strip())[:170]
                if txt:
                    with _lock:
                        STEPS.append({"at": datetime.now(timezone.utc).isoformat(), "uid": item.get("uid"), "who": "site", "text": txt})
                        del STEPS[:-60]
            if line.startswith("RESULT ") and result is None:
                try:
                    result = json.loads(line[7:])
                except ValueError:
                    result = {"status": "failed", "detail": "unreadable result"}
                got.set()   # the queue moves on now; the process may stay alive (a filled form waiting for you)
        got.set()           # the process ended without a result

    threading.Thread(target=read, daemon=True).start()
    while not got.wait(2.0):   # progress-based: a job that keeps working is never cut off, a silent one is
        if _cancel or time.time() > end or time.time() - last_out[0] > _IDLE_MINUTES * 60:
            break
    if result is None:
        try:
            if sys.platform == "win32":   # the runner and the Chrome window it opened
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=15)
            else:
                proc.kill()
        except Exception:  # noqa: BLE001
            pass
        if _cancel:
            return "failed", "stopped by you"
        if proc.poll() is not None and not _cancel and time.time() - last_out[0] <= _IDLE_MINUTES * 60 and time.time() <= end:
            return "failed", "the runner stopped without a result (see the last steps)"
        if time.time() - last_out[0] > _IDLE_MINUTES * 60:
            return "failed", f"the runner went silent for {_IDLE_MINUTES} min (killed)"
        return "failed", f"the runner was still working after {_MAX_MINUTES} min (killed)"
    return str(result.get("status") or "failed"), str(result.get("detail") or "")


_OUTCOME = {"applied": "applied", "closed": "skipped", "already_applied": "skipped"}


def _confirm_mail_later(item: dict[str, Any]) -> None:
    """After a real submit: look for the portal's "application received" mail in a background thread (second proof, never blocks the next job)."""
    started = time.time()

    def work() -> None:
        try:
            import sys

            root = str(Path(__file__).resolve().parents[2])
            if root not in sys.path:
                sys.path.insert(0, root)
            from urllib.parse import urlparse

            from applybot import mail as _mail
            from fresherpilot.apply import applicant, autoapply

            if not _mail.configured():
                return
            subj = _mail.wait_confirmation(urlparse(str(item.get("url") or "")).hostname or "", started - 60, brands=[item.get("company", "")], minutes=4)
            note = "auto-applied on the company site | confirmation e-mail received: " + subj if subj else "auto-applied on the company site | no confirmation e-mail seen in 4 min"
            applicant.set_application(item["uid"], "applied", note=note)
            autoapply._log("confirmed" if subj else "unconfirmed", {"uid": item["uid"], "title": item.get("title"), "company": item.get("company")}, note, item["uid"])
        except Exception:  # noqa: BLE001 - a proof that cannot be looked up never matters to the application
            pass

    threading.Thread(target=work, daemon=True).start()


def _finish(item: dict[str, Any], status_: str, detail: str) -> None:
    """Write the result the way the extension's results are written: log, applied mark, Telegram line."""
    from fresherpilot.apply import applicant, autoapply

    uid = item["uid"]
    event = _OUTCOME.get(status_, "failed" if status_ == "failed" else "skipped")
    label = {"applied": f"company site (Playwright): {detail[:160]}", "needs_you": f"needs you: {detail}", "blocked": f"needs you (bot check): {detail}"}.get(
        status_, detail)
    autoapply._log(event, {"uid": uid, "title": item["title"], "company": item["company"]}, label, uid)
    try:   # typed outcome per job, so automatic runs respect the retry budgets (needs_you is never retried by itself)
        from fresherpilot.apply import attempts

        code = {"applied": "applied", "needs_you": "needs_you", "blocked": "needs_you"}.get(status_) or attempts.classify_detail(event, detail)
        attempts.record(uid, code, detail)
    except Exception:  # noqa: BLE001
        pass
    with _lock:
        if status_ == "applied":
            STATE["applied"] += 1
        elif status_ in ("needs_you", "blocked"):
            STATE["needs_you"] += 1
        elif status_ == "failed":
            STATE["failed"] += 1
    if status_ == "applied":
        applicant.set_application(uid, "applied", note="auto-applied on the company site")
        _confirm_mail_later(item)
        try:
            from fresherpilot.jobs import visited
            from fresherpilot.server import _jobs_by_uids

            match = _jobs_by_uids({uid})
            if match:
                visited.mark(match, True)
        except Exception:  # noqa: BLE001
            pass
    elif event in ("skipped", "failed") and status_ not in ("needs_you", "blocked"):
        try:
            autoapply._note_outcome(event, uid, detail, {"title": item["title"], "company": item["company"]})
        except Exception:  # noqa: BLE001
            pass
    try:   # one Telegram line (through the Worker, the bot's receiver); silent if it is not reachable
        from fresherpilot.outreach import telegram_bot

        if telegram_bot._cloud() and status_ in ("applied", "needs_you", "blocked", "failed"):
            icon = {"applied": "✅", "needs_you": "✋", "blocked": "🛑", "failed": "⚠️"}[status_]
            telegram_bot._cloud_call("/api/apply/notify", {"text": f"{icon} <b>{item['company'] or item['title']}</b> ({item['ats'] or 'company site'}): "
                                                                   f"{label[:300]}"}, timeout=10)
    except Exception:  # noqa: BLE001
        pass


_mail_stop = None


def start_mailwatch() -> bool:
    """Always on while the app runs: every verification / one-time-code email in your Gmail goes to Telegram within ~20 s
    and is kept in users/<id>/otp_inbox.jsonl, where the Playwright runner takes codes from when a portal asks for one."""
    global _mail_stop
    import os

    if _mail_stop is not None:
        return True
    try:
        from fresherpilot.core import users
        from fresherpilot.outreach import messages

        pw, who = users.key("GMAIL_APP_PASSWORD"), messages.sender_address()
        if not (pw and who):
            return False
        os.environ["GMAIL_USER"], os.environ["GMAIL_APP_PASSWORD"] = who, pw
        sys.path.insert(0, str(ROOT))
        from applybot import mailwatch

        from fresherpilot.jobs import llm_filter

        def ai(system: str, user_text: str, schema: dict):   # borderline mails: the app's own AI keys decide
            content, _m = llm_filter._create(llm_filter._client(), [{"role": "system", "content": system}, {"role": "user", "content": user_text}],
                                             schema=schema, name="otp_mail", models=["openai/gpt-oss-20b"], effort="low")
            return json.loads(content)

        mailwatch.AI = ai
        _mail_stop = mailwatch.start()
        return _mail_stop is not None
    except Exception as exc:  # noqa: BLE001 — the app runs fine without it
        print(f"[mail watcher] not started: {str(exc)[:100]}", flush=True)
        return False
