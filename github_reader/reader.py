"""FresherPilot reader for GitHub Actions: reads LinkedIn and Indeed while the laptop is off and hands new
jobs to the cloud (FresherPilot Cloud), which checks them with AI and sends the Telegram alerts.

Why here: the cloud (Cloudflare) can't read LinkedIn/Indeed
(rate-limited / blocked). GitHub's runners can (measured Nov 5 2026: LinkedIn 31/32 searches + 20/20 job
pages, Indeed 360/360 jobs in 4 runs on 4 different runner IPs).

Nothing personal is in this repo: the searches and title rules come from the cloud at run time, and the cloud
address + secret are GitHub secrets (FP_CLOUD_URL, FP_CLOUD_SECRET).
"""

from __future__ import annotations

import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

CLOUD = os.environ["FP_CLOUD_URL"].rstrip("/")
HEAD = {"X-FP-Secret": os.environ["FP_CLOUD_SECRET"]}
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/130.0 Safari/537.36", "Accept-Language": "en-IN,en;q=0.9"}
LI_SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LI_JOB = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{}"
LI_GAP = 2.5          # seconds between LinkedIn requests (the laptop's pace)
OVERLAP = 10 * 60     # read 10 min further back than the last read (posts show up in search a bit late)
MIN_WINDOW = 30 * 60  # like the laptop's fast pass
MAX_DETAILS = 80      # job pages per round (the rest: next round, the window isn't advanced)
# One run loops for almost GitHub's 6 h job limit (a LinkedIn round every ~2-4 min, Indeed every 10 min); the
# cloud starts the next run (it waits in the queue meanwhile: workflow "concurrency"), so reading never stops.
RUN_TOTAL = int(os.getenv("FP_RUN_MINUTES", "340")) * 60
INDEED_EVERY = 10 * 60
MIN_ROUND = 20        # seconds: a round faster than this waits (be polite)
START = time.time()
DEADLINE = START + RUN_TOTAL
# The workflow runs 3 machines at once (separate IPs, so LinkedIn's per-IP limit isn't shared): "li0" and "li1"
# read half of the LinkedIn searches each (a round ~1 min), "indeed" loops Indeed. "all" = everything (one machine).
SHARD = os.getenv("FP_SHARD", "all")
LI_SHARDS = ("li0", "li1", "li2", "li3")   # the LinkedIn searches are split between these machines (read.yml matrix)


class CloudDown(Exception):
    pass


CLOUD_PATIENCE = 30 * 60  # s: the cloud down longer than this (e.g. D1's daily limit) = end the run cleanly


def cloud(path: str, body: dict | None = None) -> dict:
    """Call the Worker. Errors (Worker / D1 down) are retried with growing pauses instead of failing the run;
    after CLOUD_PATIENCE it raises CloudDown and main() ends the run without an error (no failure emails)."""
    began, wait = time.time(), 30
    while True:
        try:
            r = (requests.post(CLOUD + path, json=body, headers=HEAD, timeout=60) if body is not None
                 else requests.get(CLOUD + path, headers=HEAD, timeout=60))
            if r.status_code < 500 and r.status_code != 429:
                r.raise_for_status()  # 4xx (bad secret...) = a real error
                return r.json()
            err = f"HTTP {r.status_code}"
        except requests.RequestException as exc:
            if getattr(exc, "response", None) is not None and exc.response.status_code < 500:
                raise
            err = str(exc)[:120]
        if time.time() - began > CLOUD_PATIENCE or time.time() + wait > DEADLINE:
            raise CloudDown(f"cloud unreachable for {int(time.time() - began)} s ({err})")
        print(f"cloud {path.split('?')[0]}: {err}; retrying in {wait} s", flush=True)
        time.sleep(wait)
        wait = min(wait * 2, 300)


def days_ago(dt: datetime | None) -> int | None:
    return None if dt is None else max(0, (datetime.now(timezone.utc) - dt).days)


def window_for(read_at: float | None, laptop_seen_ms: int, cap_days: int) -> tuple[int, float]:
    """Seconds to read back: since the later of the last read and the laptop going quiet, plus overlap."""
    start = max(read_at or 0, laptop_seen_ms / 1000) - OVERLAP
    return int(min(cap_days * 86400, max(MIN_WINDOW, time.time() - start))), start


# ---------------------------------------------------------------- LinkedIn (guest search, like the laptop)

class Blocked(Exception):
    pass


_li_last = 0.0


def tpr(window: int) -> str:
    """f_TPR window with a few seconds of jitter. Every round used the SAME url (window = the 30 min minimum), so LinkedIn's cache could hand back
    a page a few minutes old: measured Nov 21, jobs reached us 6-11 min after posting (median 7), a few at 2-3 min. A different url every call
    cannot be served from that cache (and the extra seconds only widen the window)."""
    return f"r{window + int(time.time() * 1000) % 120}"


def li_get(url: str, params: dict | None = None) -> requests.Response | None:
    global _li_last
    for pause in (10, 30, 60):
        wait = _li_last + LI_GAP - time.time()
        if wait > 0:
            time.sleep(wait)
        _li_last = time.time()
        r = requests.get(url, params=params, headers=UA, timeout=30)
        if r.status_code == 200:
            return r
        if r.status_code in (400, 404):
            return None
        time.sleep(pause)  # 429 / 999 = rate limit
    raise Blocked("LinkedIn rate-limited this runner")


def li_cards(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for card in soup.select("div.base-search-card, div.job-search-card"):
        jid = (card.get("data-entity-urn") or "").rsplit(":", 1)[-1]
        title = card.select_one(".base-search-card__title")
        if not jid.isdigit() or not title:
            continue
        company = card.select_one(".base-search-card__subtitle")
        loc = card.select_one(".job-search-card__location")
        posted = card.select_one("time")
        age = None
        m = re.match(r"\s*(\d+)\s+(minute|hour)", posted.get_text(" ", strip=True)) if posted else None   # "12 minutes ago" / "1 hour ago"
        if m:
            age = int(m.group(1)) * (60 if m.group(2) == "hour" else 1)
        out.append({"id": jid, "age_min": age, "title": title.get_text(" ", strip=True),
                    "company": company.get_text(" ", strip=True) if company else "Unknown",
                    "location": loc.get_text(" ", strip=True) if loc else "",
                    "posted": posted.get("datetime", "") if posted else ""})
    return out


def li_detail(card: dict, within_min: int) -> dict:
    d = {"description": "", "level": "", "type": ""}
    r = li_get(LI_JOB.format(card["id"]))
    if r is not None:
        soup = BeautifulSoup(r.text, "html.parser")
        desc = soup.select_one(".show-more-less-html__markup") or soup.select_one(".description__text")
        crit = {}
        for item in soup.select(".description__job-criteria-item"):
            h, v = item.select_one("h3"), item.select_one("span")
            if h and v:
                crit[h.get_text(strip=True).lower()] = v.get_text(strip=True)
        d = {"description": desc.get_text("\n", strip=True) if desc else "",
             "level": crit.get("seniority level", ""), "type": crit.get("employment type", ""),
             # Apply button: onsite = Easy Apply on LinkedIn (mobile app), offsite = the company's site
             "apply": "site" if "apply-link-offsite" in r.text else "easy" if "apply-link-onsite" in r.text
                      or "apply-link-simple_onsite" in r.text else ""}
    try:
        posted_dt = datetime.fromisoformat(card["posted"]).replace(tzinfo=timezone.utc) if card["posted"] else None
    except ValueError:
        posted_dt = None
    return {"id": card["id"], "source": "LinkedIn", "title": card["title"], "company": card["company"],
            "location": (card["location"] if "remote" in card["location"].lower() or not card.get("remote")
                         else f"Remote, {card['location']}" if card["location"] else "Remote"),
            "experience": d["level"] or "Not specified", "posted": card["posted"],
            "posted_days": days_ago(posted_dt), "url": f"https://www.linkedin.com/jobs/view/{card['id']}/",
            "description": d["description"], "work_type": d["type"], "posted_within_min": (card["age_min"] + 1 if card.get("age_min") is not None and card["age_min"] < 180 else within_min),
            "apply_mode": d.get("apply", "")}


def read_linkedin(cfg: dict, known: set[str]) -> tuple[list[dict], bool]:
    """All searches over the window. Returns (jobs, complete)."""
    read = cfg["read"] or {}
    # a new machine split starts where the last LinkedIn read (any split) ended, not 3 days back
    last = read.get(li_key()) or max([v for k, v in read.items() if k.startswith("linkedin")] or [0]) or None
    window, _ = window_for(last, cfg["laptop_seen"], cfg["posted_within_days"])
    pages = 3 if window <= 3600 else min(40, 3 + window // 3600)  # page 1 all new = read on (a hot search has >10 new in a window)  # longer gap: read deeper
    new_cards: dict[str, dict] = {}
    searches = cfg["li_searches"]
    if SHARD in LI_SHARDS:
        searches = searches[int(SHARD[-1])::len(LI_SHARDS)]
    for title, place in searches:
        if time.time() > DEADLINE:
            return finish_li(new_cards, window), False
        params = {"keywords": title, "location": "India" if place == "Remote" else place, "f_TPR": tpr(window),
                  "f_JT": "F", "sortBy": "DD"}
        if place == "Remote":
            params["f_WT"] = "2"
        for page in range(int(pages)):
            r = li_get(LI_SEARCH, {**params, "start": page * 10})
            found = li_cards(r.text) if r is not None else []
            fresh = [c for c in found if f"LinkedIn:{c['id']}" not in known and c["id"] not in new_cards]
            for c in fresh:
                c["remote"] = place == "Remote"  # LinkedIn keeps the office city in the location: mark it
                new_cards[c["id"]] = c
            if len(found) < 10 or not fresh:
                break  # last page, or only known jobs: the rest is older
    return finish_li(new_cards, window), True


def read_linkedin_companies(cfg: dict, known: set[str]) -> tuple[list[dict], bool]:
    """One company-filtered LinkedIn search (f_C) per target company (IBM, NTT DATA, Cognizant...): their fresher jobs
    aren't searchable on their own career pages but are listed on LinkedIn (Apply then redirects to the company page).
    All roles of the company; the title rules and the AI judge them. Returns (jobs, complete)."""
    companies = cfg.get("li_companies") or []
    if SHARD in ("co0", "co1"):  # two machines: half the companies each (tier A first in both halves), a round ~35 s
        companies = companies[int(SHARD[-1])::2]
    if not companies:
        return [], True
    last = (cfg["read"] or {}).get(co_key())
    window, _ = window_for(last, cfg["laptop_seen"], cfg["posted_within_days"])
    window = min(window, 86400)  # a long gap: the last day is enough (the rest is old news for a fresher drive)
    pages = 3 if window <= 3600 else min(10, 3 + window // 3600)
    new_cards: dict[str, dict] = {}
    began = time.time()
    for name, cid in companies:
        if time.time() > DEADLINE or time.time() - began > 420:  # never hold up this machine's regular rounds for long
            return finish_li(new_cards, window), False  # not complete: the read time isn't advanced, known IDs are skipped next time
        params = {"f_C": cid, "location": "India", "f_TPR": tpr(window), "sortBy": "DD"}
        for page in range(int(pages)):
            r = li_get(LI_SEARCH, {**params, "start": page * 10})
            found = li_cards(r.text) if r is not None else []
            fresh = [c for c in found if f"LinkedIn:{c['id']}" not in known and c["id"] not in new_cards]
            for c in fresh:
                new_cards[c["id"]] = c
            if len(found) < 10 or not fresh:
                break
    print(f"LinkedIn target companies: {len(companies)} searched, {len(new_cards)} new cards")
    return finish_li(new_cards, window), True


def read_careers(cfg: dict, known: set[str], skipped: set[str]) -> tuple[list[dict], bool]:
    """Company career sites read directly (careers_src: Workday, Oracle HCM, Eightfold, Phenom, Amazon): the same openings the
    FreshersHunt blog posts hours before Telegram. India only, last posted_within_days; jobs already known are skipped, only
    new ones whose title passes the rules get a detail request. Returns (jobs, complete)."""
    import careers_src
    from concurrent.futures import ThreadPoolExecutor

    since = datetime.now(timezone.utc) - timedelta(days=cfg["posted_within_days"])

    def one(entry):
        try:
            return careers_src.list_jobs(entry, since)
        except Exception as exc:  # noqa: BLE001 — one company (e.g. Workday maintenance) never stops the rest
            print(f"Careers {entry[2]} ({entry[0]}): {type(exc).__name__}: {str(exc)[:80]}")
            return None

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(one, careers_src.COMPANIES))
    errors = sum(1 for r in results if r is None)
    cards = [c for r in results if r for c in r if f"Careers:{c['id']}" not in known and c["id"] not in skipped]
    if not cards:
        return [], errors < len(results)
    keep = cloud("/api/titles", {"titles": [c["title"] for c in cards]})["keep"]
    skipped.update(c["id"] for c, k in zip(cards, keep) if not k)  # title rules say no: not asked again this run
    passing = [c for c, k in zip(cards, keep) if k]
    print(f"Careers: {len(cards)} new cards, {len(passing)} pass the title rules ({errors} companies failed)")
    jobs = []
    for c in passing[:MAX_DETAILS]:
        careers_src.detail(c)
        try:
            posted_dt = datetime.fromisoformat(c["posted"]) if c.get("posted") else None
        except ValueError:
            posted_dt = None
        jobs.append({"id": c["id"], "source": "Careers", "title": c["title"], "company": c["company"], "location": c["location"],
                     "experience": "Not specified", "posted": c.get("posted", "")[:10], "posted_days": days_ago(posted_dt),
                     "url": c["url"], "blog_url": c.get("alt_url", ""), "description": c.get("description", ""),
                     "work_type": c.get("work_type", ""), "apply_mode": "site"})
    return jobs, errors < len(results)


def indeed_key() -> str:
    return "indeed" if SHARD in ("all", "indeed") else f"indeed_{SHARD}"


def co_key() -> str:
    return "linkedin_co" if SHARD == "all" else f"linkedin_{SHARD}"


def li_key() -> str:
    return "linkedin" if SHARD == "all" else f"linkedin_{SHARD}"


def finish_li(cards: dict[str, dict], window: int) -> list[dict]:
    if not cards:
        return []
    items = list(cards.values())
    keep = cloud("/api/titles", {"titles": [c["title"] for c in items]})["keep"]
    passing = [c for c, k in zip(items, keep) if k]
    print(f"LinkedIn: {len(items)} new cards, {len(passing)} pass the title rules")
    jobs = []
    for c in passing[:MAX_DETAILS]:
        jobs.append(li_detail(c, round(window / 60)))
    return jobs


# ---------------------------------------------------------------- Indeed (python-jobspy, like the laptop)

def read_indeed(cfg: dict, known: set[str]) -> tuple[list[dict], bool]:
    from jobspy import scrape_jobs

    window, _ = window_for((cfg["read"] or {}).get(indeed_key()), cfg["laptop_seen"], cfg["posted_within_days"])
    hours = max(1, int(window / 3600 + 0.999))
    jobs: dict[str, dict] = {}
    errors = 0
    # the role x place searches, then (Nov 14) one search per target company: Indeed's text search on the company name returns its
    # own jobs whatever the title; only rows whose company matches are kept
    # Nov 17: the company searches (~90 names) run on their own two machines (ic0 / ic1, half the names each) so every company is
    # searched every few minutes; the "indeed" machine does the role x place searches only. "all" = both (one machine).
    searches = [] if SHARD in ("ic0", "ic1") else [(role, place, None) for role in cfg["indeed_roles"] for place in cfg["places"]]
    companies = list(cfg.get("li_companies") or [])
    if SHARD in ("ic0", "ic1"):
        companies = companies[int(SHARD[-1])::2]
    if SHARD != "indeed":
        searches += [(name, "India", re.sub(r"[^a-z0-9 ]", "", name.lower()).split()[0]) for name, _cid in companies]
    for role, place, only_company in searches:
        if True:
            if time.time() > DEADLINE:
                return list(jobs.values()), False
            try:
                df = scrape_jobs(site_name=["indeed"], search_term=role, country_indeed="India",
                                 location="India" if place == "Remote" else place, is_remote=place == "Remote",
                                 hours_old=hours, results_wanted=100, description_format="markdown", verbose=0)
            except Exception as exc:  # noqa: BLE001
                errors += 1
                print("Indeed error:", str(exc)[:150])
                continue
            for row in df.to_dict("records"):
                jid = str(row.get("id") or "").removeprefix("in-")
                if not jid or jid in jobs or f"Indeed:{jid}" in known or not row.get("title"):
                    continue
                if only_company and not re.search(r"\b" + re.escape(only_company) + r"\b", re.sub(r"[^a-z0-9 ]", "", str(row.get("company") or "").lower())):
                    continue
                p = row.get("date_posted")
                pdt = datetime(p.year, p.month, p.day, tzinfo=timezone.utc) if hasattr(p, "year") else None
                text = lambda v: "" if v is None or v != v else str(v)  # noqa: E731 (NaN-safe)
                loc = text(row.get("location"))
                if place == "Remote" or row.get("is_remote"):
                    loc = loc if "remote" in loc.lower() else f"Remote, {loc}"
                elif place.lower() not in loc.lower():
                    loc = f"{place}, {loc}" if loc else place
                jobs[jid] = {"id": jid, "source": "Indeed", "title": str(row["title"]),
                             "company": text(row.get("company")) or "Unknown", "location": loc,
                             "experience": text(row.get("experience_range")) or "Not specified",
                             "posted": pdt.date().isoformat() if pdt else "", "posted_days": days_ago(pdt),
                             "url": text(row.get("job_url")), "description": re.sub(r"<[^>]+>", " ", text(row.get("description"))),
                             "work_type": text(row.get("job_type")),
                             # a company link = apply on the company's site; none = Indeed Apply (mobile app)
                             "apply_mode": "site" if text(row.get("job_url_direct")).strip() else "easy",
                             "blog_url": text(row.get("job_url_direct")).strip(),   # the company's own apply page: the auto-apply runner opens it directly
                             "posted_within_min": round(hours * 60) if hours <= 6 else None}
            time.sleep(1.0)
    items = list(jobs.values())
    if items:
        keep = cloud("/api/titles", {"titles": [j["title"] for j in items]})["keep"]
        items = [j for j, k in zip(items, keep) if k]
    return items, errors < len(searches)


def blog_poker() -> None:
    """The FreshersHunt blog check runs in the cloud every minute (cron); this machine asks for it every 20 s as well, so a drive
    published on the blog is found within ~20 s (and judged + alerted at once). Errors are ignored: the cron still runs."""
    while time.time() < DEADLINE:
        try:
            requests.post(CLOUD + "/api/tick?step=blog", json={}, headers=HEAD, timeout=60)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(20)


def main() -> int:
    force = "?force=1" if os.getenv("FP_FORCE") == "1" else ""
    do_li, do_indeed = SHARD == "all" or SHARD in LI_SHARDS, SHARD in ("all", "indeed", "ic0", "ic1")
    if SHARD == "careers":
        import threading
        threading.Thread(target=blog_poker, daemon=True).start()
    do_car = SHARD in ("all", "careers")  # company career sites: their own machine loops them back to back
    last_car = 0.0
    skipped_car: set[str] = set()
    do_co = SHARD in ("all", "co0", "co1")  # target-company searches: their own machines loop them back to back
    indeed_every = 0 if SHARD in ("indeed", "ic0", "ic1") else INDEED_EVERY  # its own machine: back to back
    last_indeed = 0.0
    last_co = 0.0  # target-company LinkedIn searches: every li_company_every_min, on one machine only
    rounds = 0
    known: set[str] = set()
    as_of = 0  # cloud time of the last known-ID list: after the first full list, only newer IDs are sent
    while time.time() < DEADLINE:
        began = time.time()
        sep = "&" if force else "?"
        boards = ",".join(b for b, on in (("LinkedIn", do_li or do_co), ("Indeed", do_indeed), ("Careers", do_car)) if on)
        try:  # settings, the known IDs of this machine's boards (after the first round: only new ones), read times
            cfg = cloud("/api/reader" + force + f"{sep}boards={boards}" + (f"&since={as_of}" if as_of else ""))
        except CloudDown as exc:
            print(f"{exc}: ending this run (the next one starts when the cloud is back)")
            return 0
        if not cfg["quiet"]:
            print("An always-on laptop app is reading the job sites: waiting.")
            known, as_of = set(), 0
            time.sleep(300)
            continue
        known |= set(cfg["known"])
        as_of = cfg.get("as_of") or 0
        line = f"round {rounds + 1} [{SHARD}]:"
        if do_li:
            read: dict[str, float] = {}
            try:
                li, done = read_linkedin(cfg, known)
                if done:
                    read[li_key()] = began
            except Blocked as exc:
                li = []
                print(exc)
                time.sleep(120)
            try:
                res = cloud("/api/ingest", {"jobs": li, "read": read})
            except CloudDown as exc:
                print(f"{exc}: ending this run")
                return 0
            line += f" LinkedIn sent {len(li)} (new {res['added']})"
        if do_co and (SHARD in ("co0", "co1") or began - last_co >= 60 * (cfg.get("li_company_every_min") or 8)):
            last_co = began
            try:
                co, done = read_linkedin_companies(cfg, known)
                res = cloud("/api/ingest", {"jobs": co, "read": {co_key(): began} if done else {}})
                line += f" Companies sent {len(co)} (new {res['added']})"
            except Blocked as exc:
                print(exc)
            except CloudDown as exc:
                print(f"{exc}: ending this run")
                return 0
        if do_car and (SHARD == "careers" or began - last_car >= 10 * 60):
            last_car = began
            try:
                cj, done = read_careers(cfg, known, skipped_car)
                res = cloud("/api/ingest", {"jobs": cj, "read": {"careers": began} if done else {}})
                line += f" Careers sent {len(cj)} (new {res['added']})"
            except CloudDown as exc:
                print(f"{exc}: ending this run")
                return 0
            except Exception as exc:  # noqa: BLE001
                print(f"Careers round failed: {type(exc).__name__}: {str(exc)[:100]}")
        if do_indeed and began - last_indeed >= indeed_every:
            last_indeed = began
            ind, done = read_indeed(cfg, known)
            try:
                res = cloud("/api/ingest", {"jobs": ind, "read": {indeed_key(): began} if done else {}})
            except CloudDown as exc:
                print(f"{exc}: ending this run")
                return 0
            line += f" Indeed sent {len(ind)} (new {res['added']})"
        rounds += 1
        print(f"{datetime.now(timezone.utc):%H:%M:%S} {line}, {time.time() - began:.0f}s", flush=True)
        time.sleep(max(0.0, (15 if SHARD in LI_SHARDS else MIN_ROUND) - (time.time() - began)))   # LinkedIn machines: the next round starts almost at once
    print(f"Done: {rounds} rounds in {(time.time() - START) / 60:.0f} min")
    return 0


def run() -> int:
    try:
        return main()
    except CloudDown as exc:  # e.g. inside a title check: end cleanly, the next run picks up from the saved read times
        print(f"{exc}: ending this run")
        return 0


if __name__ == "__main__":
    sys.exit(run())
