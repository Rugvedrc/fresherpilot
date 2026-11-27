"""Live job poller: reads the free boards all the time, so new jobs show up minutes after posting.

- LinkedIn, two kinds of turns:
  * fast pass: every search, "posted in the last 30 min", stopping at the first page of known jobs
    (~1-2 requests per search, a round of 40 searches ~3 min). The 30 min window also catches posts
    that LinkedIn shows in search a few minutes late.
  * catch-up: a search whose last complete read is older than that (after downtime) is read back to
    then, a few pages per turn (resumed where it stopped, up to LinkedIn's ~1,000 results), in a
    time budget between fast rounds, so new posts never wait behind it. Measured before (Nov 4): one
    combined round took 19.5 min, 84% of it in 9 deep searches.
- Indeed (python-jobspy), Internshala, Wellfound and Telegram channels: every cfg.LIVE_EVERY_MIN
  minutes, each in its own thread (so a slow board never delays the others).
- The regular fetch (Naukri on Apify, career pages) every cfg.SCHEDULED_FETCH_HOURS.
- When each search / board was last read is saved (live_state.json), so after the app was off the
  next read goes back to then (up to cfg.CATCHUP_DAYS) and nothing posted meanwhile is lost.
- run_now() (the "Fetch new jobs" button): every board right away, and a full LinkedIn round.

New jobs are merged into the user's list (like an extension import) and the AI check starts once
10 are waiting or after cfg.LIVE_CHECK_MIN minutes, so Groq calls stay full (fewer tokens per job).
One poller per user, started when the user opens the app; it runs with that user's settings.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from fresherpilot.core import search_config as cfg
from fresherpilot.core import users

_lock = threading.Lock()
_state: dict[str, dict[str, Any]] = {}  # uid -> poller state
_SLOW_BOARDS = ("indeed", "internshala", "wellfound", "telegram", "careers", "naukri", "freehire")
_always: dict[str, dict[str, Any]] = {}  # uid -> state of the always-on free readers (cfg.ALWAYS_BOARDS)


def status() -> dict[str, Any]:
    s = _state.get(users.current() or "")
    a = _always.get(users.current() or "")
    always = {b: info for b, info in (a["boards"] if a and a["running"] else {}).items()}
    if not s:
        return {"running": bool(always), "busy": [b for b, i in always.items() if i.get("busy")], "boards": always}
    boards = {**always, **{b: i for b, i in s["boards"].items() if s["running"] or b not in always}}
    busy = [b for b, info in boards.items() if info.get("busy")]
    sweep = s.get("sweep")
    return {"running": s["running"] or bool(always), "boards": boards, "pending_check": s["pending"], "busy": busy,
            "linkedin_round": dict(sweep) if sweep else None, "manual": dict(s["manual"]) if s.get("manual") else None}


_sync_started: set[str] = set()


def ensure_running(start_checker: Callable[[], Any], start_fetch: Callable[[], Any]) -> None:
    """Start this user's poller (once). Call from a request, so the threads run as that user.
    Manual mode (cfg.LIVE_AUTO False): only the cloud sync runs (pulls what the cloud found); reading the
    boards happens on the Fetch button (run_once)."""
    if not cfg.LIVE_POLLER:
        return
    uid = users.current()
    if not uid or not users.prefs().get("onboarded", True):
        return  # not before the user has set up their search (it would search with default settings)
    if not cfg.LIVE_AUTO:
        with _lock:
            if uid in _sync_started:
                return
            _sync_started.add(uid)
        from fresherpilot.outreach import telegram_bot

        users.thread(telegram_bot.bot_loop, lambda: True, lambda: start_checker())
        _start_always(start_checker, start_fetch)  # first: the failover readers then leave these boards to it
        users.thread(_cloud_failover, start_checker, start_fetch)
        return
    s = _start_readers(start_checker, start_fetch)
    if not s:
        return
    from fresherpilot.outreach import telegram_bot

    users.thread(telegram_bot.bot_loop, lambda: s["running"], lambda: s["check"]())  # alert buttons + /jobs, or the cloud sync


def _start_readers(start_checker: Callable[[], Any], start_fetch: Callable[[], Any]) -> dict[str, Any] | None:
    """The always-on readers: LinkedIn non-stop, the other boards every few minutes, Naukri on Apify."""
    uid = users.current() or ""
    with _lock:
        if uid in _state and _state[uid]["running"]:
            return None
        s = _state[uid] = _new_state(start_checker, start_fetch)
    users.thread(_linkedin_loop, s)
    for board in _SLOW_BOARDS:
        if board in cfg.LIVE_BOARDS and not (board in cfg.ALWAYS_BOARDS and _always.get(uid, {}).get("running")):
            users.thread(_board_loop, s, board)
    users.thread(_fetch_loop, s)
    return s


def _start_always(start_checker: Callable[[], Any], start_fetch: Callable[[], Any]) -> None:
    """Manual mode: the free readers that run whenever the app is open (cfg.ALWAYS_BOARDS: Naukri's own search,
    freehire). Own state file, so they never overwrite the LinkedIn / failover read times."""
    uid = users.current() or ""
    with _lock:
        if _always.get(uid, {}).get("running"):
            return
        s = _always[uid] = _new_state(start_checker, start_fetch, "live_state_always.json")
    for board in cfg.ALWAYS_BOARDS:
        if board in cfg.LIVE_BOARDS:
            users.thread(_board_loop, s, board)


def always_status() -> dict[str, Any]:
    s = _always.get(users.current() or "")
    return {"running": bool(s and s["running"]), "boards": dict(s["boards"]) if s else {}}


FAILOVER_EVERY = 180  # s between cloud health checks
# Boards the cloud normally brings every few minutes, all day: no new job from one of them for this long = that cloud reader stopped
# (Nov 24: GitHub blocked the reader repo; LinkedIn + Indeed silently stopped at 04:00 and nothing told the owner).
STALL_BOARDS = ("LinkedIn", "Indeed")
STALL_AFTER_S = 2 * 3600
STALL_OK_S = 30 * 60   # the cloud brings that board again (a job found in the last 30 min): the laptop hands back


def _cloud_sources_since(seconds: float) -> set[str] | None:
    """Boards the CLOUD found at least one job of in the last `seconds` (asked from the cloud itself: the laptop's own list mixes in what the
    laptop read). None = the cloud could not be asked."""
    from fresherpilot.outreach import telegram_bot

    since = int((time.time() - seconds) * 1000)
    seen: set[str] = set()
    try:
        for _ in range(6):   # pages of 300, oldest first
            rows = telegram_bot._cloud_call(f"/api/jobs?since={since}", timeout=25).get("jobs") or []
            for r in rows:
                seen.add(str(r.get("id") or "").partition(":")[0])
                since = max(since, int(r.get("found_at") or 0))
            if len(rows) < 300 or all(b in seen for b in STALL_BOARDS):
                break
    except Exception:  # noqa: BLE001
        return None
    return seen


_STALL_MEMO: dict[str, Any] = {"at": 0.0, "val": {}}


def stalled_boards(now: float | None = None) -> dict[str, float]:
    """{board: seconds without a new job from the cloud (at least STALL_AFTER_S)} for the boards the cloud normally brings all day.
    Asked from the cloud at most every ~3 min."""
    now = now or time.time()
    if now - _STALL_MEMO["at"] < 170:
        return _STALL_MEMO["val"]
    seen = _cloud_sources_since(STALL_AFTER_S)
    val = {} if seen is None else {b: float(STALL_AFTER_S) for b in STALL_BOARDS if b not in seen}
    _STALL_MEMO.update(at=now, val=val)
    return val


FAILOVER_AFTER = 2    # failed checks in a row before the laptop takes over (~6 min)
RECOVER_AFTER = 5     # good checks in a row before it hands back (~15 min)


def _cloud_failover(start_checker: Callable[[], Any], start_fetch: Callable[[], Any]) -> None:
    """Manual mode: while the app is open, if the cloud is down (Worker error, D1 daily limit...), this laptop reads
    every board itself, like the old always-on mode, until the cloud has been healthy for a while again."""
    from fresherpilot.outreach import telegram_bot

    if not telegram_bot._cloud():
        return
    from fresherpilot.core import power

    bad = good = 0
    live: dict[str, Any] | None = None
    why = ""   # "cloud" = the whole cloud is down, "stall" = some boards stopped arriving from it
    while True:
        if not power.is_on():   # paused: no failover readers either
            power.wait_on(60)
            continue
        try:
            # cheap: an index range on found_at that returns nothing; any D1 / Worker failure raises
            telegram_bot._cloud_call(f"/api/jobs?since={int(time.time() * 1000)}", timeout=25)
            good, bad = good + 1, 0
        except Exception as exc:  # noqa: BLE001
            bad, good = bad + 1, 0
            err = str(exc)[:120]
        stalls = stalled_boards() if bad == 0 else {}
        if live is None and (bad >= FAILOVER_AFTER or stalls):
            live = _start_readers(start_checker, start_fetch)
            if live:
                why = "cloud" if bad >= FAILOVER_AFTER else "stall"
                if why == "cloud":
                    msg = "⚠️ The cloud is down, so your laptop is reading every job site now. Keep the app open; it hands back when the cloud is fine again."
                    print(f"[failover] cloud down ({err}): this laptop now reads every job site itself", flush=True)
                else:
                    names = " and ".join(stalls)
                    msg = (f"⚠️ The cloud has brought no new {names} jobs for over {STALL_AFTER_S // 3600} hours: its reader for these boards has stopped. Your laptop reads every "
                           "board now while the app is open, and hands back when the cloud brings them again.")
                    print(f"[failover] boards stalled in the cloud: {names}: this laptop reads every board itself", flush=True)
                LAST_FAILOVER.update(why=why, since=time.time(), boards=list(stalls))
                try:
                    telegram_bot.send(msg)
                except Exception:  # noqa: BLE001
                    pass
        elif live is not None and ((why == "cloud" and good >= RECOVER_AFTER) or (why == "stall" and good >= RECOVER_AFTER and _boards_back())):
            live["running"] = False
            live = None
            LAST_FAILOVER.update(why="", since=time.time(), boards=[])
            print("[failover] the cloud brings every board again: the laptop stops reading (manual mode again)", flush=True)
        time.sleep(FAILOVER_EVERY)


LAST_FAILOVER: dict[str, Any] = {"why": "", "since": 0.0, "boards": []}


def _boards_back() -> bool:
    seen = _cloud_sources_since(STALL_OK_S)
    return seen is not None and all(b in seen for b in STALL_BOARDS)


def _new_state(start_checker: Callable[[], Any], start_fetch: Callable[[], Any], file: str = "live_state.json") -> dict[str, Any]:
    saved = _load_state(file)
    return {"running": True, "boards": {}, "pending": 0, "first_pending": None, "file": file, "block_n": {},
                           "li_last": {tuple(k.split("", 1)): v for k, v in (saved.get("li_last") or {}).items() if "" in k},
                           "read_at": dict(saved.get("read_at") or {}), "li_more": set(),
                           "li_page": {tuple(k.split("\x1f", 1)): v for k, v in (saved.get("li_page") or {}).items() if "\x1f" in k},
                           "li_deep_start": {},
                           "due": {}, "sweep": None, "known": {}, "known_at": 0.0,
                           "check": start_checker, "fetch": start_fetch}


def run_once(start_checker: Callable[[], Any], start_fetch: Callable[[], Any], hours: float | None = None) -> bool:
    """Manual mode, the Fetch button: every board once and one LinkedIn round (last MANUAL_LI_HOURS), saving
    jobs as they come; then the readers stop. False = a manual fetch is already running.
    hours = look back this far (1, 3, 24..., CATCHUP_DAYS*24 = "all time"); None = latest (since each board's last
    read). Jobs already in the list are never opened again, whatever the window."""
    uid = users.current() or ""
    with _lock:
        old = _state.get(uid)
        if old and old.get("running"):
            return False
        s = _state[uid] = _new_state(start_checker, start_fetch)
    searches = _li_searches() if "linkedin" in cfg.LIVE_BOARDS else []
    always_on = bool(_always.get(uid, {}).get("running"))
    boards = [b for b in _SLOW_BOARDS if b in cfg.LIVE_BOARDS and not (always_on and b in cfg.ALWAYS_BOARDS and not hours)]
    s["sweep"] = {"done": 0, "total": len(searches)}
    # For the progress card: which boards this fetch reads, when it started (ETA) and finished.
    s["manual"] = {"started": time.time(), "finished": None, "li_total": len(searches),
                   "boards": boards + (["linkedin"] if searches else [])}

    def one_board(board: str) -> None:
        now = time.time()
        last = s["read_at"].get(board)
        _note(s, board, busy=True)
        try:
            back = hours if hours else (None if last is None else (now - last) / 3600)
            _add(s, board, _SLOW[board](s, back))
            s["read_at"][board] = now
            _note(s, board, busy=False, ok_at=now)
        except Exception as exc:  # noqa: BLE001
            _note(s, board, busy=False, error=str(exc)[:200])

    def run() -> None:
        from fresherpilot.jobs import free_boards, llm_filter

        threads = [users.thread(one_board, b) for b in boards]
        keep = lambda t: llm_filter.title_excluded(t) is None  # noqa: E731
        window = int((hours or cfg.MANUAL_LI_HOURS) * 3600)
        wide = bool(hours) and hours > 3  # a long look-back: walk more pages, don't stop at the first known page
        for search in searches:
            _note(s, "linkedin", busy=True, searches=len(searches), last_search=f"{search[0]} @ {search[1]}")
            try:
                res = free_boards.linkedin([search], window / 3600, _known(s, "LinkedIn"), keep, minutes=5, seconds=window,
                                           stop_on_known=not wide, max_pages=40 if wide else 5,
                                           on_batch=lambda jobs: _add(s, "linkedin", jobs if wide else _within(jobs, window / 60)))
                if res["blocked"]:
                    _note(s, "linkedin", busy=False, error=res["blocked"])
                    break
            except Exception as exc:  # noqa: BLE001
                _note(s, "linkedin", error=str(exc)[:200])
            s["sweep"]["done"] += 1
        _note(s, "linkedin", busy=False, ok_at=time.time())
        for t in threads:
            if t is not None and hasattr(t, "join"):
                t.join(timeout=600)
        _save_state(s)
        s["sweep"] = None
        s["manual"]["finished"] = time.time()
        s["running"] = False
        if s["pending"]:
            s["check"]()
            s["pending"], s["first_pending"] = 0, None

    users.thread(run)
    # Naukri (free JSON search) and freehire already run all the time while the app is open (_start_always): a "latest"
    # fetch leaves them alone; a fetch with a look-back window (hours) reads them once over that window too.
    return True


def run_now() -> bool:
    """Every live board now (the "Fetch new jobs" button), plus one full round of LinkedIn searches."""
    s = _state.get(users.current() or "")
    if not s:
        return False
    for board in _SLOW_BOARDS:
        if not s["boards"].get(board, {}).get("busy"):
            s["due"][board] = 0
    if "linkedin" in cfg.LIVE_BOARDS:
        s["sweep"] = {"done": 0, "total": len(_li_searches())}
        _note(s, "linkedin", busy=True)
    return True


def stop(uid: str | None) -> None:
    """Stop a user's poller (account deleted). Its threads end after their current step."""
    s = _state.pop(uid or "", None)
    if s:
        s["running"] = False


# ---------------------------------------------------------------- helpers

def _state_path(file: str = "live_state.json"):
    return users.path(file)


def _load_state(file: str = "live_state.json") -> dict[str, Any]:
    try:
        return json.loads(_state_path(file).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — missing / broken: start fresh
        return {}


def _save_state(s: dict[str, Any]) -> None:
    try:
        data = {"li_last": {f"{t}\x1f{p}": v for (t, p), v in s["li_last"].items()}, "read_at": s["read_at"],
                "li_page": {f"{t}\x1f{p}": v for (t, p), v in s.get("li_page", {}).items()}}
        _state_path(s.get("file") or "live_state.json").write_text(json.dumps(data), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _known(s: dict[str, Any], source: str) -> set[str]:
    """IDs of jobs already in the list. Read from the cache file every 10 minutes (it can hold
    thousands of jobs); jobs this poller adds are added to the set right away."""
    from fresherpilot.jobs import apify_jobs

    if time.time() - s["known_at"] > 600:
        by: dict[str, set[str]] = {}
        for j in (apify_jobs.load_cache() or {}).get("jobs") or []:
            by.setdefault(str(j.get("source")), set()).add(str(j.get("id")))
        from fresherpilot.jobs import archive

        for src, ids in archive.archived_by_source().items():  # archived jobs still count as known
            by.setdefault(src, set()).update(ids)
        s["known"], s["known_at"] = by, time.time()
    return s["known"].setdefault(source, set())


def _places() -> list[str]:
    from fresherpilot.jobs.apify_jobs import _locations

    cities, remote = _locations()
    return cities + (["Remote"] if remote else []) if (cities or remote) else ["India"]


def _li_searches() -> list[tuple[str, str]]:
    prefs = users.prefs()
    terms = list(dict.fromkeys([*prefs["linkedin_titles"], *(prefs.get("linkedin_queries") or [])]))
    return [(t, p) for t in terms for p in _places()]


def _within(jobs: list[dict[str, Any]], minutes: float) -> list[dict[str, Any]]:
    """LinkedIn / Indeed give only a posting DATE (late at night "yesterday" in their time zone, so alerts
    said "1 day ago" for jobs minutes old). A live read asks for "posted in the last N minutes", so the
    job is at most that old when found: saved here, shown as "< N min ago" (telegram_bot.age_label)."""
    for j in jobs:
        j["posted_within_min"] = round(minutes)
    return jobs


def _note(s: dict[str, Any], board: str, **info: Any) -> None:
    b = s["boards"].setdefault(board, {"added": 0})
    b.update(info, at=datetime.now(timezone.utc).isoformat())


def _add(s: dict[str, Any], board: str, jobs: list[dict[str, Any]]) -> None:
    from fresherpilot.jobs import apify_jobs

    added = apify_jobs.merge_external(jobs, "live")["added"] if jobs else 0
    for j in jobs:
        _known(s, str(j.get("source"))).add(str(j.get("id")))
    b = s["boards"].setdefault(board, {"added": 0})
    b["added"] = b.get("added", 0) + added
    _note(s, board, last_added=added, error=None)
    if added:
        s["pending"] += added
        s["first_pending"] = s["first_pending"] or time.time()
    _maybe_check(s)


def _maybe_check(s: dict[str, Any]) -> None:
    if s["pending"] and (s["pending"] >= 10 or time.time() - (s["first_pending"] or 0) >= cfg.LIVE_CHECK_MIN * 60):
        s["check"]()
        s["pending"], s["first_pending"] = 0, None


# ---------------------------------------------------------------- LinkedIn (continuous)

LI_FRESH_SECONDS = 30 * 60   # fast pass window
LI_FRESH_PAGES = 5           # a fast pass reads at most this many pages (50 jobs) per search
LI_DEEP_BUDGET = 75          # seconds of catch-up after each fast round
LI_DEEP_PAGES = 8            # pages per catch-up turn (then it resumes there next time)


def _linkedin_loop(s: dict[str, Any]) -> None:
    from fresherpilot.jobs import free_boards, llm_filter

    keep = lambda t: llm_filter.title_excluded(t) is None  # noqa: E731
    while s["running"]:
        if "linkedin" not in cfg.LIVE_BOARDS:
            time.sleep(60)
            continue
        try:
            searches = _li_searches()
            if not searches:
                time.sleep(60)
                continue
            # 1) fast pass over every search
            for search in searches:
                if not s["running"]:
                    return
                start = time.time()
                _note(s, "linkedin", busy=bool(s.get("sweep")), searches=len(searches), last_search=f"{search[0]} @ {search[1]}")
                res = free_boards.linkedin([search], LI_FRESH_SECONDS / 3600, _known(s, "LinkedIn"), keep, minutes=5,
                                           seconds=LI_FRESH_SECONDS, stop_on_known=True, max_pages=LI_FRESH_PAGES,
                                           on_batch=lambda jobs: _add(s, "linkedin", _within(jobs, LI_FRESH_SECONDS / 60)))
                if res["blocked"]:
                    _note(s, "linkedin", busy=False, error=res["blocked"])
                    time.sleep(120)  # rate-limited: wait, then carry on
                    continue
                last = s["li_last"].get(search)
                if last is not None and start - last <= LI_FRESH_SECONDS - 120 and not res.get("more"):
                    s["li_last"][search] = start  # read without a gap up to now
                sweep = s.get("sweep")
                if sweep:
                    sweep["done"] += 1
                    if sweep["done"] >= sweep["total"]:
                        s["sweep"] = None
                _note(s, "linkedin", busy=bool(s.get("sweep")), ok_at=time.time(), error=None)
                _maybe_check(s)
            _save_state(s)
            # 2) catch-up turns in a time budget
            _li_catch_up(s, searches, free_boards, keep)
            _save_state(s)
        except Exception as exc:  # noqa: BLE001 — never let the loop die
            _note(s, "linkedin", busy=False, error=str(exc)[:200])
            time.sleep(60)


def _li_catch_up(s: dict[str, Any], searches: list[tuple[str, str]], free_boards, keep) -> None:
    """Read searches with a gap (never read, or last complete read older than the fast window) back to
    their last complete read, a few pages per turn, for at most LI_DEEP_BUDGET seconds."""
    until = time.time() + LI_DEEP_BUDGET
    now = time.time()
    behind = [x for x in searches if s["li_last"].get(x) is None or now - s["li_last"][x] > LI_FRESH_SECONDS - 120]
    behind.sort(key=lambda x: s["li_last"].get(x) or 0)  # longest gap first
    for search in behind:
        if time.time() > until or not s["running"]:
            return
        last = s["li_last"].get(search)
        begin = s["li_deep_start"].setdefault(search, time.time())  # when this catch-up started
        window = (cfg.POSTED_WITHIN_DAYS * 86400 if last is None
                  else int(min(cfg.CATCHUP_DAYS * 86400, max(LI_FRESH_SECONDS, begin - last + 300))))
        page = s["li_page"].get(search, 0)
        _note(s, "linkedin", last_search=f"{search[0]} @ {search[1]} (catching up, page {page + 1})")
        res = free_boards.linkedin([search], window / 3600, _known(s, "LinkedIn"), keep, minutes=5, seconds=window,
                                   stop_on_known=False, first_page=page, max_pages=LI_DEEP_PAGES, max_new=25,
                                   on_batch=lambda jobs: _add(s, "linkedin", jobs))
        if res["blocked"]:
            _note(s, "linkedin", error=res["blocked"])
            time.sleep(120)
            return
        if res.get("more"):  # 25 new opened, or the page limit of this turn: resume there next time
            s["li_page"][search] = max(page, res["next_page"] - 1)  # re-read the last page: never skips
        else:
            s["li_page"].pop(search, None)
            s["li_deep_start"].pop(search, None)
            s["li_last"][search] = begin  # complete back to the gap; the fast pass covers since `begin`
        _note(s, "linkedin", ok_at=time.time(), error=None)
        _maybe_check(s)


# ---------------------------------------------------------------- other boards (every few minutes)

def _indeed(s: dict[str, Any], since_h: float | None) -> list[dict[str, Any]]:
    from fresherpilot.jobs import free_boards

    hours = cfg.POSTED_WITHIN_DAYS * 24 if since_h is None else max(1, min(cfg.CATCHUP_DAYS * 24, since_h + 0.5))
    jobs = free_boards.indeed(list(users.prefs()["roles"]), _places(), hours)
    return _within(jobs, hours * 60) if hours <= 6 else jobs



def _telegram(s: dict[str, Any], since_h: float | None) -> list[dict[str, Any]]:
    """New posts of the user's public Telegram channels (one page per channel when up to date)."""
    from fresherpilot.jobs import free_boards

    channels = [str(c) for c in users.prefs().get("telegram_channels") or [] if str(c).strip()]
    if not channels:
        return []
    hours = cfg.TELEGRAM_FIRST_DAYS * 24 if since_h is None else max(0.25, min(cfg.CATCHUP_DAYS * 24, since_h + 0.25))
    known = _known(s, "Telegram")
    jobs, errors = free_boards.telegram(channels, hours, pages=1 if hours <= 6 else 30, skip_ids=known)
    jobs = [j for j in jobs if j["id"] not in known]
    if errors and not jobs:
        raise RuntimeError("; ".join(errors)[:200])
    return jobs


def _internshala(s: dict[str, Any], since_h: float | None) -> list[dict[str, Any]]:
    from fresherpilot.jobs import free_boards

    return free_boards.internshala(list(users.prefs()["internshala_queries"]), _known(s, "Internshala"))


def _wellfound(s: dict[str, Any], since_h: float | None) -> list[dict[str, Any]]:
    from fresherpilot.jobs import free_boards

    roles = list(dict.fromkeys(list(users.prefs()["linkedin_titles"]) + list(cfg.WELLFOUND_EXTRA_ROLES)))
    return free_boards.wellfound(roles, _places(), _known(s, "Wellfound"))


def _careers(s: dict[str, Any], since_h: float | None) -> list[dict[str, Any]]:
    """Company career pages (free APIs), openings since the last read (first read: the last 3 weeks)."""
    from fresherpilot.jobs import ats_jobs

    hours = cfg.CAREERS_FIRST_DAYS * 24 if since_h is None else max(1.0, min(cfg.CATCHUP_DAYS * 24, since_h + 1))
    jobs, _errors = ats_jobs.fetch(hours)
    known = _known(s, "Careers")
    return [j for j in jobs if str(j.get("id")) not in known]


def _naukri(s: dict[str, Any], since_h: float | None) -> list[dict[str, Any]]:
    """Naukri's own search (free): the role terms + the target companies, jobs posted since the last read (first read: a day)."""
    from fresherpilot.jobs import free_boards, llm_filter

    prefs = users.prefs()
    keep = lambda t: llm_filter.title_excluded(t) is None  # noqa: E731
    hours = 24.0 if since_h is None else max(0.5, min(72.0, since_h + 0.5))
    terms = [r for r in prefs["roles"] if r.lower() not in cfg.NAUKRI_SKIP_TERMS] + list(cfg.NAUKRI_COMPANY_TERMS)
    # a rotating slice per round (Naukri asked for a captcha when every term was searched every 5 min); with a slice, a term waits a few rounds,
    # so its window is the last day (Naukri filters jobAge=1 itself) and the known-id stop keeps it to ~1 page per search
    n = max(1, int(cfg.NAUKRI_FREE_TERMS_PER_ROUND))
    start = s.setdefault("nk_rot", 0) % len(terms)
    terms = (terms[start:] + terms[:start])[:n]
    s["nk_rot"] = (start + n) % len(cfg.NAUKRI_COMPANY_TERMS + [r for r in prefs["roles"] if r.lower() not in cfg.NAUKRI_SKIP_TERMS])
    hours = 24.0
    jobs: list[dict[str, Any]] = []
    for exp in cfg.naukri_passes(prefs):
        jobs += free_boards.naukri(terms, _places(), hours, _known(s, "Naukri"), experience=exp, keep=keep)
    return jobs


def _freehire(s: dict[str, Any], since_h: float | None) -> list[dict[str, Any]]:
    """freehire.me: India tech jobs from company career sites and boards we don't read (first read: a day)."""
    from fresherpilot.jobs import apify_jobs, free_boards, llm_filter

    hours = 24.0 if since_h is None else max(0.5, min(72.0, since_h + 0.5))
    keep = lambda j: llm_filter.title_excluded(j["title"]) is None and apify_jobs.in_wanted_location(j)  # noqa: E731
    known = _known(s, "Freehire") | _known(s, "Careers")
    return free_boards.freehire(hours, known, keep=keep)


_SLOW = {"indeed": _indeed, "internshala": _internshala, "wellfound": _wellfound, "telegram": _telegram, "careers": _careers,
         "naukri": _naukri, "freehire": _freehire}


def _board_loop(s: dict[str, Any], board: str) -> None:
    from fresherpilot.jobs import free_boards

    from fresherpilot.core import power

    while s["running"]:
        now = time.time()
        if now < s["due"].get(board, 0):
            time.sleep(5)
            continue
        if not power.is_on():  # "Pause all": no reading
            power.wait_on(60)
            continue
        last = s["boards"].get(board, {}).get("ok_at") or s["read_at"].get(board)  # saved: survives restarts
        _note(s, board, busy=True)
        try:
            jobs = _SLOW[board](s, None if last is None else (now - last) / 3600)
            _add(s, board, jobs)
            _note(s, board, busy=False, ok_at=now)
            s["read_at"][board] = now  # the read started now: the next one goes back to here
            _save_state(s)
            s["due"][board] = time.time() + cfg.LIVE_EVERY_MIN.get(board, 30) * 60
            s["block_n"][board] = 0
        except free_boards.NaukriBlocked as exc:
            n = s["block_n"][board] = s["block_n"].get(board, 0) + 1
            pause = min(240, cfg.NAUKRI_BLOCK_PAUSE_MIN * 2 ** (n - 1))
            _note(s, board, busy=False, error=f"{exc}; paused {pause} min")
            print(f"[naukri] captcha asked (406): pausing the free Naukri reader {pause} min", flush=True)
            s["due"][board] = time.time() + pause * 60
        except free_boards.WellfoundBlocked as exc:
            _note(s, board, busy=False, error=str(exc))
            s["due"][board] = time.time() + 3 * 3600  # blocked: leave it alone for 3 hours
        except Exception as exc:  # noqa: BLE001
            _note(s, board, busy=False, error=str(exc)[:200])
            s["due"][board] = time.time() + 10 * 60
        _maybe_check(s)


def _fetch_loop(s: dict[str, Any]) -> None:
    """The regular fetch: Naukri (Apify, budget-capped), career pages, Telegram. Its own boards'
    fetch times count (the poller's merges also touch the list's "fetched_at")."""
    from fresherpilot.jobs import apify_jobs

    while s["running"]:
        try:
            stamps = ((apify_jobs.load_cache() or {}).get("source_fetched_at") or {}).values()
            ages = [h for h in (apify_jobs._hours_since(t, datetime.now(timezone.utc)) for t in stamps) if h is not None]
            fetched = min(ages) if ages else None
            if fetched is None or fetched >= cfg.SCHEDULED_FETCH_HOURS:
                s["fetch"]()
                wait = cfg.SCHEDULED_FETCH_HOURS * 3600
            else:
                wait = (cfg.SCHEDULED_FETCH_HOURS - fetched) * 3600
        except Exception:  # noqa: BLE001
            wait = 600
        end = time.time() + max(60, wait)
        while s["running"] and time.time() < end:
            _maybe_check(s)
            time.sleep(30)
