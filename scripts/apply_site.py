"""Apply to ONE company-career-site job, here on this laptop (no cloud runner): a real Chrome window, the same engine the
cloud runner uses (applybot), local AI keys, local account list.

    python -m scripts.apply_site --url <apply link> --title "<title>" --company "<company>" [--uid UID] [--live]
                                 [--keep 15]

Without --live it fills everything and stops before the final Submit (the window stays open `--keep` minutes so you can
read it and press Submit yourself). With --live the final Submit is pressed. The last stdout line is
`RESULT {"status": ..., "detail": ...}` (applied | needs_you | blocked | closed | already_applied | failed | skipped).
Verification codes: Gmail first (GMAIL_APP_PASSWORD in .env), else asked on Telegram through the Worker (Telegram
allows one receiver, the Worker); nothing else touches the cloud."""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _load_env() -> None:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")


def _user_dir() -> Path:
    d = next((Path(p).parent for p in glob.glob(str(ROOT / "users" / "*" / "applicant_profile.json"))), None)
    if not d:
        raise SystemExit("No applicant_profile.json found (finish the profile in the app first)")
    return d


def local_ai(system: str, user: str, schema: dict):
    """The app's own AI keys (.env GROQ_API_KEY.. / NVIDIA_API_KEY..) instead of the Worker's."""
    from fresherpilot.jobs import llm_filter

    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    # Speed (owner, Nov 20: "very slowly"): the 20b model answers a page plan in ~2-4 s, the 120b in ~10-15 s. 20b first; the strong model
    # takes over while the engine reports a stuck page (cloud.hard).
    from applybot import cloud as _cloud

    models = ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"] if _cloud.hard else ["openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3.8-27b"]   # every Groq model first, NVIDIA last (llm_filter._create)
    content, _model = llm_filter._create(llm_filter._client(), messages, schema=schema, name="apply_fields", models=models, effort="low")
    return json.loads(content).get("r")


def _free_profile(profile: Path) -> bool:
    """Close Chrome processes whose command line names THIS profile folder (leftovers of an earlier runner), then remove Chrome's stale lock
    files. Returns True when something was freed. Never touches a Chrome started on any other profile (the owner's own browser)."""
    import subprocess

    if sys.platform != "win32":
        return False
    freed = False
    try:
        needle = str(profile).replace("'", "''")
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | Where-Object { $_.CommandLine -and $_.CommandLine.Contains('"
                              + needle + "') } | ForEach-Object { $_.ProcessId }"], capture_output=True, text=True, timeout=30).stdout
        pids = [int(x) for x in out.split() if x.strip().isdigit()]
        for pid in pids:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=15)
        freed = bool(pids)
        # wait until they are really GONE: a Chrome tree takes seconds to die, and a new Chrome started meanwhile hands itself to the dying one
        # and closes with it (Dec 5 Genpact: "The Chrome window was closed before the application finished" 12 s after this)
        for _ in range(30):
            if not pids:
                break
            left = subprocess.run(["powershell", "-NoProfile", "-Command",
                                   "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | Where-Object { $_.CommandLine -and $_.CommandLine.Contains('"
                                   + needle + "') } | Measure-Object | ForEach-Object { $_.Count }"], capture_output=True, text=True, timeout=30).stdout.strip()
            if left in ("", "0"):
                break
            time.sleep(0.5)
        if pids:
            time.sleep(1.0)
    except Exception:  # noqa: BLE001
        pass
    for lock in ("lockfile", "SingletonLock", "SingletonCookie", "SingletonSocket"):
        try:
            (profile / lock).unlink()
            freed = True
        except OSError:
            pass
    return freed


def _clean_exit_mark(profile: Path) -> None:
    """Chrome that was force-closed marks its profile "Crashed" and RESTORES the old session on the next start, replacing the tab the runner
    holds (Dec 5: Genpact "Target page, context or browser has been closed" 3 s into goto). Mark the last exit as clean before each launch."""
    pref = profile / "Default" / "Preferences"
    try:
        d = json.loads(pref.read_text(encoding="utf-8"))
        prof = d.setdefault("profile", {})
        if prof.get("exit_type") != "Normal" or prof.get("exited_cleanly") is not True:
            prof["exit_type"] = "Normal"
            prof["exited_cleanly"] = True
            pref.write_text(json.dumps(d), encoding="utf-8")
    except (OSError, ValueError):
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--title", default="")
    ap.add_argument("--company", default="")
    ap.add_argument("--uid", default="")
    ap.add_argument("--live", action="store_true", help="press the final Submit (default: fill only)")
    ap.add_argument("--keep", type=float, default=15.0, help="minutes the window stays open when it needs you")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--resume", default="", help="PDF to upload instead of the master resume (the job's tailored resume)")
    ap.add_argument("--record", action="store_true", help="after a run started by hand: write the result into the app (applied mark, log, Telegram line) like a queued run does")
    ap.add_argument("--recover-first", action="store_true", help="the portal account exists but its password is unknown: reset it by email first (user name = your email)")
    a = ap.parse_args()
    _load_env()
    if a.recover_first:
        os.environ["APPLYBOT_RECOVER_FIRST"] = "1"
    ud = _user_dir()
    profile = json.loads((ud / "applicant_profile.json").read_text(encoding="utf-8"))
    os.environ.setdefault("GMAIL_USER", profile["personal"]["email"])
    resume = a.resume if a.resume and os.path.exists(a.resume) else next(iter(sorted(glob.glob(str(ud / "*Resume.pdf")))), "")
    if not resume:
        print('RESULT ' + json.dumps({"status": "failed", "detail": "no resume PDF in the user folder"}))
        return 1

    try:   # the resume text is part of the facts the AI decides from (skills, projects, dates)
        from pypdf import PdfReader

        profile["resume_text"] = chr(10).join(pg.extract_text() or "" for pg in PdfReader(resume).pages)[:5000]
    except Exception:  # noqa: BLE001
        pass
    from applybot import brain, cloud

    brain.MEM_DIR = ud / "site_memory"

    accounts_file = ud / "site_accounts.json"
    try:
        accounts = json.loads(accounts_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        accounts = []

    def account(domain: str, email: str) -> None:   # local list instead of the Worker's table
        if domain not in accounts:
            accounts.append(domain)
            accounts_file.write_text(json.dumps(accounts), encoding="utf-8")

    cloud.ai = local_ai
    cloud.alive = lambda job_id: None
    cloud.account = account
    # verification codes keep using cloud.otp_request / otp_wait (Gmail first in the engine, Telegram via the Worker)

    from playwright.sync_api import sync_playwright

    from applybot.engine import Run

    job = {"id": 0, "url": a.url, "title": a.title, "company": a.company, "uid": a.uid}
    with sync_playwright() as p:
        browser = None
        ctx = None
        # The runner's OWN Chrome profile (users/<id>/chrome_profile): it stays signed in to the owner's Google account (signed in once by hand with
        # `python -m scripts.google_signin`), so "Sign in with Google" on any portal just picks the account: no password typed, no Google security
        # check. Cookies of every portal persist in it too. If the profile cannot be opened (a stale Chrome holds it) a temporary one is used.
        for attempt in (0, 1):
            try:
                _clean_exit_mark(ud / "chrome_profile")
                ctx = p.chromium.launch_persistent_context(str(ud / "chrome_profile"), channel="chrome", headless=a.headless,
                                                           args=["--disable-blink-features=AutomationControlled", "--hide-crash-restore-bubble",
                                                                 "--disable-session-crashed-bubble"], ignore_default_args=["--enable-automation"],
                                                           viewport={"width": 1366, "height": 850}, locale="en-IN", timezone_id="Asia/Kolkata")
                try:   # the window must be alive: a Chrome that handed itself to a dying leftover is closed already
                    (ctx.pages[0] if ctx.pages else ctx.new_page()).evaluate("1")
                except Exception as exc2:  # noqa: BLE001
                    try:
                        ctx.close()
                    except Exception:  # noqa: BLE001
                        pass
                    raise RuntimeError(f"the new Chrome window died at once ({str(exc2)[:60]})") from exc2
                print("using the runner's own Chrome profile (signed in to Google once)", flush=True)
                break
            except Exception as exc:  # noqa: BLE001
                ctx = None
                # Dec 4 audit: 15 of 43 runs fell back to a temporary profile (no saved logins) because a Chrome left over from an earlier runner
                # still held THIS profile folder ("Target page, context or browser has been closed" = Chrome handed the launch to that process).
                # Only Chrome processes started on the runner's own profile folder are closed; the owner's normal Chrome uses another folder.
                if attempt == 0 and _free_profile(ud / "chrome_profile"):
                    print("closed a leftover runner Chrome that held the profile: trying again", flush=True)
                    continue
                print(f"own Chrome profile not available ({str(exc)[:60]}): temporary profile", flush=True)
                break
        if ctx is None:
            try:   # the real Chrome (visible): far fewer bot challenges than the bundled headless Chromium
                browser = p.chromium.launch(channel="chrome", headless=a.headless, args=["--disable-blink-features=AutomationControlled"],
                                            ignore_default_args=["--enable-automation"])
            except Exception:  # noqa: BLE001
                browser = p.chromium.launch(headless=a.headless, args=["--disable-blink-features=AutomationControlled"])
        # Saved login per portal (cookies after a successful sign-in + MFA): the next run for the same portal is already signed in,
        # so no new sign-in, no new code e-mail (owner, Nov 18: repeated logins / codes are a lock-out risk)
        from urllib.parse import urlparse

        host = (urlparse(a.url).hostname or "site").removeprefix("www.")
        sess_dir = ud / "site_sessions"
        sess_dir.mkdir(exist_ok=True)
        sess_file = sess_dir / f"{host}.json"
        state = str(sess_file) if sess_file.exists() and time.time() - sess_file.stat().st_mtime < float(os.environ.get("APPLYBOT_SESSION_H", "72")) * 3600 else None
        if ctx is None:
            ctx = browser.new_context(viewport={"width": 1366, "height": 850}, locale="en-IN", timezone_id="Asia/Kolkata", storage_state=state)
            if state:
                print("using the saved login for " + host, flush=True)
        # Career sites ask "allow location access?" (Micron...): the page freezes behind Chrome's prompt. Allow it with the coordinates of the
        # candidate's OWN city (profile), so nothing waits for a click.
        try:   # owner, Nov 20: any permission a page asks for is granted (location, notifications, clipboard); camera / microphone are never needed
            ctx.grant_permissions(["geolocation", "notifications", "clipboard-read", "clipboard-write"])
        except Exception:  # noqa: BLE001
            pass

        def _accept_dialog(d) -> None:   # alert / confirm / beforeunload popups would freeze the page: OK them
            try:
                d.accept()
            except Exception:  # noqa: BLE001
                pass

        ctx.on("page", lambda pg: pg.on("dialog", _accept_dialog))
        try:
            geo = {"pune": (18.5204, 73.8567), "mumbai": (19.0760, 72.8777), "bengaluru": (12.9716, 77.5946), "bangalore": (12.9716, 77.5946), "hyderabad": (17.3850, 78.4867)}
            c = geo.get(str((profile.get("personal") or {}).get("city") or "").strip().lower())
            if c:
                ctx.set_geolocation({"latitude": c[0], "longitude": c[1], "accuracy": 50})
                ctx.grant_permissions(["geolocation"])
        except Exception:  # noqa: BLE001
            pass

        def save_session() -> None:
            try:
                ctx.storage_state(path=str(sess_file))
            except Exception:  # noqa: BLE001
                pass
        ctx.set_default_timeout(15000)
        if os.environ.get("APPLYBOT_LIGHT", "0") == "1":   # images, video and fonts are most of a page's CPU / GPU cost and no form needs them
            def _light(route) -> None:
                try:
                    if route.request.resource_type in ("image", "media", "font"):
                        route.abort()
                    else:
                        route.continue_()
                except Exception:  # noqa: BLE001
                    pass

            try:
                ctx.route("**/*", _light)
            except Exception:  # noqa: BLE001
                pass
        try:
            shots = ud / "site_shots"
            shots.mkdir(exist_ok=True)
            os.environ["APPLYBOT_SHOT"] = str(shots / (re.sub(r"[^A-Za-z0-9_-]+", "_", a.uid or "job") + ".png"))
        except Exception:  # noqa: BLE001
            pass
        run = Run(ctx, job, profile, accounts, resume, not a.live)
        status, detail = "failed", "runner error"
        try:
            status, detail = run.run()
        except Exception as exc:  # noqa: BLE001
            detail = f"runner error: {str(exc)[:200]}"
        save_session()
        if detail.startswith("DRY RUN"):   # keep what the final review page said, so what was filled can be checked afterwards
            try:
                vals = run.page.evaluate("""() => [...document.querySelectorAll('input:not([type=hidden]):not([type=password]),select,textarea')].map(e => {
                    const v = e.tagName === 'SELECT' ? (e.options[e.selectedIndex] || {}).text : (e.type === 'checkbox' || e.type === 'radio' ? (e.checked ? 'checked' : '') : e.value);
                    return v ? ((e.labels && e.labels[0] && e.labels[0].innerText) || e.name || e.getAttribute('aria-label') || '').trim().slice(0, 60) + ': ' + String(v).slice(0, 200) : ''; }).filter(Boolean).join('\\n')""")
                (ud / "site_shots" / (re.sub(r"[^A-Za-z0-9_-]+", "_", a.uid or "job") + "_review.txt")).write_text(
                    run.page.inner_text("body")[:12000] + "\n\n=== FORM VALUES ===\n" + str(vals or "")[:8000], encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass
        print("RESULT " + json.dumps({"status": status, "detail": detail[:500], "steps": run.steps[-12:]}), flush=True)
        if a.record and a.uid:   # a run started by hand is not seen by the app's queue: record it the same way the queue does
            try:
                from fresherpilot.apply import site_apply
                site_apply._finish({"uid": a.uid, "title": a.title, "company": a.company, "ats": ""}, status, detail)
                print("recorded in the app", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"could not record in the app: {str(exc)[:80]}", flush=True)
        if status not in ("applied", "already_applied"):   # evidence for every run that did not finish: what the page looked like + the last steps
            try:
                import shutil
                from datetime import datetime
                from fresherpilot.apply import failures as _fl
                fdir = ud / "failures" / (datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + re.sub(r"[^A-Za-z0-9_-]+", "_", a.uid or "job")[:60])
                fdir.mkdir(parents=True, exist_ok=True)
                shot = os.environ.get("APPLYBOT_SHOT")
                if shot and os.path.exists(shot):
                    shutil.copy(shot, fdir / "page.png")
                (fdir / "meta.json").write_text(json.dumps({
                    "uid": a.uid, "title": a.title, "company": a.company, "url": a.url, "status": status, "code": _fl.classify(detail, status), "detail": detail[:500],
                    "steps": run.steps[-25:], "at": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False, indent=1), encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass
        # Stay alive in the SAME window and take instructions: users/<id>/site_cmd/<uid>.json = {"answers": {"Employer": "..."}, "cmd": "continue"}.
        # Continuing re-enters the loop from the page that is open (no new sign-in, no new code mail).
        cmd_dir = ud / "site_cmd"
        cmd_dir.mkdir(exist_ok=True)
        cmd_file = cmd_dir / ((a.uid.replace(":", "_") or "job") + ".json")
        end_wait = time.time() + a.keep * 60
        errors = 0
        while status in ("needs_you", "blocked") and not a.headless and time.time() < end_wait:
            try:
                if all(pg.is_closed() for pg in ctx.pages):   # the window was closed
                    break
                if cmd_file.exists():
                    cmd = json.loads(cmd_file.read_text(encoding="utf-8"))
                    cmd_file.unlink()
                    for lab, val in (cmd.get("answers") or {}).items():
                        profile.setdefault("custom_answers", {})[lab] = val
                    print("continuing in the open window", flush=True)
                    status, detail = run.run(resume=True)
                    save_session()
                    print("RESULT " + json.dumps({"status": status, "detail": detail[:500], "steps": run.steps[-12:]}), flush=True)
                    end_wait = time.time() + a.keep * 60
                run.page.wait_for_timeout(1500) if not run.page.is_closed() else time.sleep(1.5)
                errors = 0
            except Exception as exc:  # noqa: BLE001
                # a tab that closed or navigated while we waited must NOT end the wait (Amazon sign-in, Nov 23: the window vanished 3 minutes in while the
                # owner was still meant to sign in). Only a window that is really gone, or a run of errors, ends it.
                errors += 1
                print(f"waiting for you: {str(exc)[:80]} ({errors})", flush=True)
                try:
                    if not [pg for pg in ctx.pages if not pg.is_closed()] or errors >= 8:
                        break
                    run.page = next(pg for pg in ctx.pages if not pg.is_closed())
                except Exception:  # noqa: BLE001
                    break
                time.sleep(1.5)
        try:   # the window is gone: the row stops being "waiting for you" in the app
            for m in sorted((ud / "failures").glob("*" + re.sub(r"[^A-Za-z0-9_-]+", "_", a.uid or "job")[:60]), reverse=True)[:1]:
                meta = json.loads((m / "meta.json").read_text(encoding="utf-8"))
                meta["ended"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                (m / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        try:
            ctx.close()
            if browser:
                browser.close()
        except Exception:  # noqa: BLE001
            pass
    # Real Chrome keeps background processes on the runner's profile after its window closes; the NEXT job then had to kill them and its
    # relaunched window died with them (Dec 5: Genpact, Amadeus, Knowledgesprint, KPIT all "window closed" in 13 s). Free it now, cleanly.
    try:
        _free_profile(ud / "chrome_profile")
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
