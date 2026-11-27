# FresherPilot laptop app: root causes of slowness and waste (time, CPU, memory, disk, AI tokens)

All local numbers were measured on 2026-11-24 between 11:11 and 11:45 IST, on the owner's laptop, with the app running (PID 16544, started 11:11). The app was not restarted, no fetch or AI check was triggered, and no credit was spent. Benchmarks ran in a separate Python process with read-only access to `users/54502d27b483/`. Scratch scripts: `C:\Users\RUGVED\AppData\Local\Temp\claude\cd538a3d0c8604c6\d8a04580-2fc8-46bd-b0c1-c14b7bb05884\scratchpad\{lag_an,usage_an,usage2,bench,bench2,launch_bench}.py`. "Local:" sources are project files or measurements, not web pages.

Headline: after the Nov 18 archive (24k jobs down to 4,248 live jobs) the JSON files themselves are no longer the main cost. The main costs are now:
1. **AI token volume from the company-site apply runner.** It uses up the Groq daily quota that the laptop shares with the cloud, so the work falls back to NVIDIA, which is 4-7x slower. This is the biggest cause of "very very slow".
2. **One write invalidates everything.** Any single verdict, visited mark or application write triggers a whole-file read-merge-rewrite, then a whole-list rebuild.
3. **Timer loops with no events.** The live Easy Apply tick runs every 5 s and re-evaluates the same rejected jobs.
4. **Disk growing without limits.** About 1 GB of Chrome profiles, plus unbounded logs and JSONL files.

## Q1. What are the biggest files and how often are they fully rewritten?

### Takeaway
The two hot files are about 15 MB each: `jobs_cache.json` (15.7 MB) and `llm_verdicts.json` (14.6 MB). **91% of the verdicts file is dead weight**: 52,668 entries, of which only 4,868 belong to live jobs. Both files are rewritten in full, pretty-printed, on every change. `_update_cache` even re-reads and re-parses the whole verdicts file from disk before each write. That costs about 0.3 s with the GIL held, plus a 15 MB disk write, for every 10-job AI chunk and every 3-minute cloud sync. The real fix is row-level storage (SQLite in WAL mode). A cheap first step is to move the unreferenced verdicts out (14.6 MB to about 1.4 MB) and stop the disk re-read.

### Cited Findings
- **Sizes in `users/54502d27b483/`:**
  - jobs_cache.json 15,697,762 B; llm_verdicts.json 14,640,747 B.
  - autoapply_steps.jsonl 2.2 MB (4,732 lines); ai_usage.jsonl 1.57 MB (9,838 lines); visited.json 834 KB; autoapply_log.jsonl 565 KB (2,464 lines); applications.json 199 KB; autoapply_prefs.json 163 KB.
  - Directories: archive/ 29 MB; failures/ 13 MB; site_shots/ 15 MB; site_sessions/ 4 MB; site_memory/ 669 KB (141 files).
  - **Chrome profiles: chrome_profile/ 447 MB (Default 427 MB) + applybot_profile/ 521 MB, about 0.97 GB together.**
  - A leftover 0-byte `jobs_cache.json.7712.4200.tmp` from Nov 19.
  - — Local: `du`/`ls` of users/54502d27b483
- **jobs_cache.json content:** 4,248 jobs (LinkedIn 2,274, Indeed 923, Naukri 553, Careers 211, Telegram 208, Internshala 46, Wellfound 33). **Descriptions are 12.75 MB of the 15.7 MB (81%)**; median description 2,540 chars, p90 5,946. — Local: usage_an.py
- **llm_verdicts.json content:** 52,668 entries. Only **4,868 (9.2%)** are reachable from live jobs through `job_key`/`fit_key`/`intern_key`/`instructions_key`. The rest belong to archived jobs or older prompt versions (keys are `sha256(PROMPT_VERSION + title + company + experience + work_type + description)`, llm_filter.py:350-355). The largest fields are `reason` 1.9 MB and `model` 0.6 MB (the model name is repeated in every entry). — Local: llm_filter.py; one-off count script
- **The verdict write path** (`llm_filter._update_cache`, llm_filter.py:331-342) runs under a lock:
  - `_read_disk()` (full `json.loads`), merge, then `json.dumps(data, indent=1, ensure_ascii=False)`, then `users.write_atomic` (temp file + `os.replace`, with up to 20 retries on Windows `PermissionError`, users.py:231-248).
  - Measured: `json.loads` of the verdicts file **151 ms**, `json.dumps indent=1` **113 ms**, read 30 ms. That is about 0.3 s of GIL-held CPU plus a 14.6 MB write per call.
  - Callers: every AI chunk, `forget()`, and **every cloud sync that brings verdicts** (telegram_bot.py:390-393).
  - — Local: llm_filter.py:331; bench.py
- **Jobs file writes** are whole-file `json.dumps(payload, indent=2)` at apify_jobs.py:977, 1054 and 1072, server.py:160 and archive.py:181. Cost: dumps 59 ms (orjson 20 ms), loads 52 ms. **`cloud_sync` calls the non-shared `apify_jobs.load_cache()` (a full parse) every 3 minutes** just to pick the ≤400 LinkedIn/Indeed IDs for the heartbeat (telegram_bot.py:358-360). It then calls `merge_external` (a full rewrite) when new jobs arrive. — Local: telegram_bot.py:342-418; bench.py
- **Other files rewritten whole on each change:** visited.json (visited.py:110, indent=1), autoapply_prefs.json (autoapply.py:115, indent=1), search_prefs (users.py:709), cloud_sync.json (every 3 min, telegram_bot.py:415), site_apply state (site_apply.py:74), archive seen/stats. — Local: grep of `write_atomic`
- **A rewrite also invalidates the whole list.** `_pack_key` (server.py:1043-1045) includes the mtimes of jobs_cache, llm_verdicts, visited, applications, outreach_log and contacts. Any single write therefore throws away the packed list and rebuilds `_pack` over every job.
  - `_pack` takes **2.03 s cold / 0.45 s warm** for 4,248 jobs, plus encode + gzip 0.13 s (6.27 MB raw to 1.37 MB gzip).
  - In cProfile, `cached_verdict` takes 0.61 s of the 0.80 s, because it re-runs `decide()` (0.35 s) for every job on every rebuild: `explicit_years` 0.17 s, `has_fresher_text` 0.12 s, 10,417 `re.search` calls.
  - In the Nov 19-24 lag log, `users.write_atomic` was on a thread stack in **80 of 289** event-loop stalls, and `llm_filter.job_key` in 67.
  - — Local: server.py:471-510, 1043, 1091-1127; bench2.py; logs/lag.txt
- **`rejected=false`, the endpoint the new UI uses, measured 2.8 s.** The same list with `slim=true` (rejected jobs included) took 0.088 s. The gzip memo is checked by object identity (`hit[0] is not result`, server.py:1068), so after a stale-while-revalidate swap the request re-encodes the list inline. The UI calls exactly this endpoint (web/js/core.js:135) and reloads it every ≥9 s while a fetch or AI rating is running (core.js:212-214). — Local: timed `requests.get`
- **JSON library speed.** orjson 3.11.7 is already installed. It claims dumps about 10x and loads about 2x faster than stdlib json. **It holds the GIL for the whole call**, so it shortens stalls but does not remove them. Indent is limited to `OPT_INDENT_2`. — [orjson README](https://github.com/ijl/orjson)
  - Measured here: dumps jobs 59 ms → 20 ms; loads verdicts 151 ms → 68 ms; loads jobs 52 ms → 56 ms (no gain).
- **SQLite WAL mode** lets readers and one writer work at the same time. Writes are still serialised. Recommended practice is to set `PRAGMA journal_mode=WAL` once (it persists), set a busy timeout, start write transactions with `BEGIN IMMEDIATE`, and keep them short. Long-running readers hold back checkpoints, so the WAL file grows. — [SQLite WAL](https://www.sqlite.org/wal.html); [Charles Leifer, Going fast with SQLite and Python](https://charlesleifer.com/blog/going-fast-with-sqlite-and-python/)

### Inferences
- **Cost scales with total data, not with what changed.** Each event (one verdict, one visited click, one cloud sync) costs a full parse + dump + write of a 15 MB file, plus a full list rebuild of about 0.5-2 s. With about 10-job AI chunks and 3-minute syncs, the process spends seconds per minute moving the same bytes. The work is GIL-bound, so the uvicorn event loop stalls (median 0.9 s, p90 2.0 s).
- **Root fix: one SQLite database per user** (`users/<id>/fp.db`, WAL, `synchronous=NORMAL`). Proposed layout:

  | Table | Columns / purpose |
  |---|---|
  | `jobs` | uid PK, source, id, title, company, location, first_seen, posted, experience, work_type, url, desc_hash; indexes on first_seen and on (title, company) |
  | `job_text` | uid, description. Separate table so list queries never touch the 12.7 MB of text |
  | `verdicts` | key PK, kind (facts/fit/intern/instr), prompt_version, json, created_at |
  | `marks` | uid, kind (visited/applied/never), at, keys |
  | `list_rows` | uid PK, the packed JSON row, updated when a job, verdict or mark of that uid changes |
  | log tables | the append-only logs |

  - **Expected gain:** a verdict write drops from about 300 ms CPU + 15 MB I/O to under 1 ms; a list change touches one row. The list endpoint becomes `SELECT json FROM list_rows ORDER BY ...`, or keeps a memo patched per uid. `cloud_sync`'s heartbeat ID pick becomes an indexed query.
  - **Migration risk: high blast radius.** Every module calls `load_cache()` / `_load_cache()`. Other processes also read these files: `scripts/apply_site.py`, `recheck`, `check_filter`, the archive. Python's `sqlite3` connections are per-thread unless `check_same_thread=False`.
  - **Mitigation:** a `store.py` facade with the same function names; dual-write for a week; a one-shot import; a JSON export command for scripts and backups.
- **Cheap first steps (low risk, hours of work):**
  - (a) Move verdict keys that no live job references into the archive. This cuts the file to about 1.4 MB, about 10x less work per write.
  - (b) In `_update_cache`, merge into the in-memory dict when the file's mtime is unchanged, instead of `_read_disk()` every time.
  - (c) Use compact orjson (no indent) for the jobs and verdicts files.
  - (d) Memoize `decide()` per (job_key, prefs mtime), so a list rebuild stops re-running regexes for 4k jobs.
  - (e) Fix the `rejected=false` memo by keying it on the `_pack_key`, not on object identity.
  - (f) Give `cloud_sync` `load_cache_shared()`.
  - (g) Drop the `model` string from each verdict, or intern it.

### Gaps
- No write counter exists, so the actual number of full rewrites per hour of each file was not measured. The rate is inferred from the call sites. A counter in `write_atomic` (name, bytes, ms) would settle it.
- The SQLite gain is projected, not benchmarked on this data.

## Q2. Which threads run continuously, how often, and what do they scan?

### Takeaway
Nine threads stay resident. Idle cost is modest: 1.55 CPU-s per 30 s, about 5% of one core, with 221-326 MB RAM. Two loops do repeated full work that events would make unnecessary:
- **`live_loop` every 5 s**: it re-evaluates every fresh, AI-rejected job forever within its 6 h window, because only jobs it started are remembered.
- **`cloud_sync` every 3 min**: a full parse of the jobs file just for the heartbeat.

Separately, the UI polls 3-4 endpoints every 1.8-4 s. These are cheap when warm (3-26 ms), but each write makes the next poll pay the rebuild. A full 1 MB list reload runs every ≥9 s while work is active.

### Cited Findings
- **Process sample:** 9 threads; working set 221-273 MB, private 326 MB; 92 CPU-s in the first ~25 min after start (including warm-up); 1.55 CPU-s in a quiet 30 s window. — Local: `Get-Process` samples
- **Resident loops:**

  | Loop | Interval | What it does each time | Source |
  |---|---|---|---|
  | `_ai_consumer` | 20 s | `_unchecked_count()` (memoised on `_pack_key`) + `autoapply.watchdog()`; forces `_start_checker` every 30th tick (10 min) to re-open stale free rejects | server.py:1941-1957 |
  | `autoapply.live_loop` | `LIVE_EVERY_S = 5` | See the next bullet | autoapply.py:746, 822-829 |
  | `_cloud_failover` | 180 s | Calls cloud `/api/jobs?since=now` as a health probe | live_poller.py:94, 110-129 |
  | `telegram_bot.cloud_loop` | 3 min | `cloud_sync`: full `load_cache()`, heartbeat, paged `/api/jobs`, `_update_cache`, `merge_external`, actions, `_push_marks` (which re-reads several JSON files), write `cloud_sync.json` | telegram_bot.py:342-418 |
  | `_archive_loop` | 90 s after start, then every 6 h | Archive pass | server.py:180-184 |
  | Gmail IMAP watcher | continuous | `github_reader/applybot/mailwatch.py:61/105`, present in 284 of 289 lag dumps | — |
  | `contacts.prefetch` | 0.6 s per company | One-shot background walk | contacts.py:451-469 |
  | Long-polled `/api/autoapply/pending?wait=25` | — | Held open by the extension | — |
  | `_warm_jobs` / `preview_cached` | once at start | Warm-up | — |

  — Local: server.py, autoapply.py, live_poller.py, telegram_bot.py
- **Each `live_tick` (autoapply.py:767-815):**
  - `load_prefs()` parses the 163 KB `autoapply_prefs.json`; this happens twice per tick, because `eligible_jobs` calls it again.
  - A scan of all jobs for `first_seen ≥ now-6h`.
  - `eligible_jobs(only=recent)`, which calls:
    - `applicant.applications()` (199 KB parse);
    - `emailed_only()`, which **re-reads and json-parses all 2,464 lines of `autoapply_log.jsonl`** (6.9 ms now; it grows with the log);
    - `_jobs_by_uids(applied_uids)`, which normalises every applied job and builds `visited.keys` (regex) for each;
    - `cached_verdict` / `decide()` for each recent job.
  - `LIVE["tried"]` is only filled for jobs that were actually started (autoapply.py:806-815). So a fresh job the AI rejected is re-examined **every 5 s for 6 h**, about 4,300 times.
  - The lag dump at 11:35:18 today (6.4 s stall) shows `live_tick` inside `load_prefs` read_text while `cloud_sync` was inside `load_cache` read_text.
  - — Local: autoapply.py; logs/lag.txt
- **Lag log** (`logs/lag.txt`, 2.3 MB, 33,711 lines, never rotated): 289 stalls Nov 19-24 (84 / 74 / 38 / 12 / 70 / 11 per day); median 0.9 s, p90 2.0 s. Two entries of 38,806 s and 1,241 s are sleep/hibernate artefacts, not CPU. Project frames most often on stacks, besides idle loops:

  | Frame | Stalls |
  |---|---|
  | `server.autoapply_pending` | 149 |
  | `autoapply.live_loop` | 113 |
  | `eligible_jobs` | 116 |
  | `llm_filter._update_cache` | 110 |
  | `cached_verdict` | 107 |
  | `job_key` | 90 |
  | `write_atomic` | 82 |
  | `server._pack` | 77 |
  | `prescreen` | 77 |
  | `_normalized_jobs` | 69 |
  | `contacts.prefetch` | 49 |
  | `apify_jobs._same_post` | 17 |
  | `visited._load` | 11 |

  — Local: lag_an.py
- **Historical `[slow]` requests (all logs/app_*.log):**
  - **AI-bound:** 244 × `POST /api/autoapply/decide` (median 5.8 s, max 68.9 s); 21 × `POST /api/autofill` (median 7.0 s).
  - **Data-bound:** 63 × `GET /api/today` (median 2.3 s); 17 × `GET /api/jobs` (median 8.5 s, max 45.2 s); 6 × `POST /api/autoapply` (start; median 32.3 s); 4 × `/api/dashboard` (median 6.5 s).
  - Most of the data-bound ones predate the archive.
  - — Local: lag_an.py over logs/
- **UI polling (web/js):**
  - core.js:178 + 222: `/api/status` + `/api/pipeline` + `/api/autoapply` every 4 s (1.8 s while active, 8 s when the tab is hidden).
  - now.js:146: `/api/today` every 6 s.
  - apply.js:182: a 2 s local tick.
  - core.js:212: `/api/jobs?slim=true&rejected=false` (1.05 MB gzip, 3.84 MB JSON parsed in the browser) every ≥9 s during a fetch or rating.
  - Warm server cost: status 3-8 ms (230 B), pipeline 4-5 ms (277 B), autoapply 4-19 ms (11.5 KB), today 24-26 ms (34.8 KB). Cold (first call after an invalidation): autoapply 168 ms, today 444 ms.
  - — Local: timed requests
- **SSE is built in.** FastAPI added native Server-Sent Events in 0.135.0 (`fastapi.sse.EventSourceResponse`, yield `ServerSentEvent` with event/id/retry). The installed version is 0.141.1, so no new dependency is needed. — [FastAPI SSE tutorial](https://fastapi.tiangolo.com/tutorial/server-sent-events/); [FastAPI SSE reference](https://fastapi.tiangolo.com/reference/sse/)

### Inferences
- **Polling is not the CPU problem by itself** (warm endpoints answer in milliseconds). The problem is the combination: writes invalidate everything, then the next poll or the 9 s list reload pays the rebuild and moves 1 MB. The browser also re-parses 3.8 MB each time.
- **Root fix: an in-process event bus.** Publish `job_added`, `verdict_written(uid)`, `mark_changed(uid)` and `apply_state` events.
  - `_ai_consumer` waits on `job_added` instead of a 20 s sleep.
  - `live_loop` runs on `verdict_written(decision=keep)` and on "extension came back", instead of every 5 s. As an interim fix, add every job it examined (including rejected ones) to `tried`, keyed by verdict version.
  - The list memo is patched per uid.
  - **One SSE stream** (`/api/events`) pushes status/pipeline/apply diffs and changed list rows. This replaces 3-4 polls and the 9 s full-list reload with a few hundred bytes per change.
  - **Expected gain:** idle CPU close to 0; no full-list transfers while working; UI latency drops from up to 4 s to immediate.
  - **Risk:** medium. SSE through the shared `ui.js` progress bar and offline banner needs a keep-alive and reconnect; the Chrome extension still uses its long-poll, which is fine.
- **`emailed_only()` and `load_prefs()`** should be memoised on file mtime: two `stat` calls instead of parsing 0.7 MB every 5 s.
- **Move the Gmail IMAP watcher out of the server process** (or make it IDLE-based), so network reads and parsing don't share the GIL with request handling.

### Gaps
- Per-thread CPU was not sampled (py-spy would give it, but it was not installed and running it was not needed for the read-only scope). Attribution relies on the lag dumps.
- The browser-side cost of parsing 3.8 MB every 9 s was not measured.

## Q3. Is the laptop still re-judging jobs the cloud already judged? Where are AI tokens spent?

### Takeaway
**Job checking is not the laptop's problem:** since Nov 10 the laptop made only 224 job_facts calls, and cloud verdicts are imported. **92% of the laptop's AI tokens go to applying**: apply_fields, next_action and form_answers together are 11.3M of 12.3M tokens since Nov 10.

The cloud uses the **same Groq keys** (`deploy.py:226` sends `users.key("GROQ_API_KEY")`, the merged key list). It burns 0.74-2.07M tokens a day on job checking, with a 22.6% call failure rate and 2.7% cache hits. Laptop and cloud together exceed the roughly 2.4M/day Groq ceiling (4 keys × 3 models × 200K TPD) on apply-heavy days. The overflow went to NVIDIA nemotron: 3.27M tokens on Nov 23 alone, at about 15 s per page plan versus 2-4 s on Groq.

That fallback, not file I/O, is the main reason company-site applying feels "very very slow". The planner prompt puts the job-specific GOAL line before the static candidate facts, which defeats Groq's prefix cache. And the laptop doesn't log cached tokens at all.

### Cited Findings
- **Laptop AI tokens by step, Nov 10-24** (`users/<id>/ai_usage.jsonl`):

  | Step | Calls | Tokens | Avg input |
  |---|---|---|---|
  | apply_fields | 2,071 | 7,607,294 | 3,451 |
  | next_action | 1,754 | 2,294,805 | 1,224 |
  | form_answers | 471 | 1,369,373 | 2,745 |
  | job_facts | 224 | 507,967 | — |
  | title_screen | 256 | 145,689 | — |
  | skill_fit | 91 | 182,447 | — |
  | skill_fit_recheck | 21 | 42,315 | — |
  | apply_instructions | 58 | 80,042 | — |

  The log has no cached-token field (fields: at, in, key, model, out, reasoning, step, total). — Local: usage_an.py
- **Laptop tokens per day by model:**

  | Day | NVIDIA nemotron-3-ultra | Groq |
  |---|---|---|
  | Nov 18 | 1.61M | 0.38M |
  | Nov 19 | 0.82M | 0.52M |
  | Nov 20 | 0.70M | 0.51M |
  | Nov 23 | **3.27M** | 1.55M (20b 1.00M, 120b 0.31M, qwen 0.24M) |
  | Nov 24, by 11:30 | — | 0.68M (20b 406K, 120b 211K, qwen 62K) |

  On Nov 23, apply_fields alone was 3.96M. — Local: usage2.py; `/api/usage?days=7` on the laptop
- **Cloud AI usage, 7 days** (D1 `ai_usage` via `GET <cloud>/api/usage?days=7`, one cheap call):
  - About **9.67M tokens**, 0.74-2.07M a day.
  - By step: job_facts 2,893 calls / 5.21M tokens (input 4.62M, **cached 124K = 2.7%**); title_screen 4,783 calls / 2.57M (cached 108K); skill_fit 1,010 / 1.38M; skill_fit_recheck 242 / 0.42M; forward_extract 35 / 79K.
  - **Failures: 2,028 of 8,972 calls (22.6%)**, including 1,072 for job_facts.
  - `reuse` skipped 1,474 AI answers.
  - By model: gpt-oss-120b 4.41M, qwen3.8-27b 3.01M, gpt-oss-20b 2.07M, NVIDIA 0.18M.
  - — Local: cloud_usage.json (scratchpad)
- **Groq limits (Developer-plan base table):** gpt-oss-120b, gpt-oss-20b and qwen3.8-27b each have 30 RPM, 1K RPD, 8K TPM, 200K TPD. The free tier is not listed separately. "Cached tokens do not count towards your rate limits." Remaining TPM is reported in `x-ratelimit-remaining-tokens`. — [Groq rate limits](https://console.groq.com/docs/rate-limits)
- **Groq prompt caching:**
  - Supported only on gpt-oss-20b, gpt-oss-120b and gpt-oss-safeguard-20b.
  - Cached input tokens get a 50% discount and **don't count toward rate limits**.
  - Minimum prefix 128-1024 tokens depending on the model; the cache expires after about 2 h unused (the page also says "a few hours", which is inconsistent).
  - **Only exact prefix matches hit, so static content must come first and dynamic content (IDs, queries) last.**
  - Reported in `usage.prompt_tokens_details.cached_tokens`.
  - — [Groq prompt caching](https://console.groq.com/docs/prompt-caching)
- **The planner prompt order defeats the cache.** `github_reader/applybot/plan.py:175` builds the user message as `GOAL: apply to '<title>' at '<company>'`, then `CANDIDATE FACTS` (up to 3,500 chars of resume text when needed), then memory, history and page. So the large per-user static block sits behind a per-job line. `scripts/apply_site.local_ai` (lines 41-51) tries gpt-oss-20b, then 120b, then qwen, then NVIDIA. — Local: plan.py, apply_site.py
- **AI time per page.** On the mock portal, an AI page plan took about 6-7 s (form seen at 1 s, plan at 8 s; logs/portal_run8.txt). Per CLAUDE.md, NVIDIA is 4-7x slower than Groq 20b (15 s vs 2-4 s per page plan). — Local: logs/portal_run8.txt; CLAUDE.md
- **Duplicate judging is small.** The laptop imports cloud verdicts in `cloud_sync` (`_cloud_verdict` → `_update_cache`, telegram_bot.py:385-393). Its own job_facts count (224 since Nov 10) is under 1% of the cloud's (2,893 in 7 days). — Local

### Inferences
- **Root cause of the slowness:** the laptop and cloud share one Groq budget with no allocation. On apply-heavy days the site runner's 3-5M tokens a day exhaust Groq, so every later page plan runs on NVIDIA at about 15 s. On top of that, a share of cloud calls fail and retry: 22.6% failures, many likely 429s from the shared TPM.
- **Root fix: a token budget and router shared by laptop and cloud.**
  - A small D1 table or Worker endpoint holds the per-key, per-model TPD spent (both sides already log tokens).
  - Fixed priority: (1) job checking for alerts (5-10 min goal), (2) Easy Apply decide, (3) company-site planning.
  - The apply runner gets, say, about 1M Groq tokens a day and is told when it should use NVIDIA, instead of discovering it through 429s.
  - Keys could be split by role (for example 2 keys for the cloud, 2 for the laptop) to stop TPM contention.
  - Before each call, read `x-ratelimit-remaining-tokens` and pick a key that fits, instead of sending and failing.
- **Prompt caching** (expected large gain, low risk):
  - Reorder planner and autofill prompts: system rules + candidate facts (static per user, ≥1,024 tokens) first; goal, page and history last.
  - Do the same for cloud job_facts/title_screen: static system prompt + schema first, so that exceeding the 1,024-token minimum matters.
  - Log `cached_tokens` on the laptop.
  - Cached tokens are free against rate limits, so if about 2,000 of apply_fields' 3,451-token average input is a cacheable prefix, roughly half of the input stops counting against the 200K TPD and 8K TPM. That would directly delay the switch to NVIDIA. This is unverified until measured.
- **Fewer and smaller calls:**
  - Send only the empty required fields and the move buttons, not the whole page snapshot, to apply_fields.
  - Extend `plancache` reuse.
  - Batch more items per `title_screen` call in the cloud: 4,783 calls at about 425 input tokens each mostly repeat the same system prompt.
  - Raise reuse in the cloud (`findReusable` already saves 1,474 calls).
- **Verdict reuse by content hash** already exists (job_key = sha256 of the text). A `PROMPT_VERSION` bump invalidates every verdict. Keying facts on a facts-prompt version separate from the decision rules (`decide()` already re-derives decisions from facts) keeps old facts valid after a rule-only change.

### Gaps
- Groq's free-tier limits are not shown on the public page (only Developer-plan base limits). The 200K TPD figure matches CLAUDE.md's own measurement, but the exact free values come from the console's limits page.
- The cause of the cloud's 22.6% failures (429 TPM vs daily limit vs timeouts) is not broken down in `/api/usage`.
- The cache-hit gain after reordering is an estimate; it needs a before/after on `cached_tokens`.

## Q4. Best practices and root-fix designs: SQLite/JSON, orjson, SSE, GIL, Playwright reuse, LLM cost

### Takeaway
Per-job process and Chrome startup is **not** a dominant cost. Measured here it is about 2.8 s per job (a fresh Python, the Playwright driver and a Chrome launch with an empty profile), against 6-15 s per AI page and several AI pages per job. A persistent browser worker is worth doing for robustness and roughly 3 s per job, but the token router and prompt caching come first.

For data, the fixes ranked by impact: SQLite WAL with per-row updates (or at least verdict pruning plus in-memory merge), memoised `decide()`, events plus SSE, and orjson as a constant-factor improvement only (it keeps holding the GIL).

### Cited Findings
- **Launch cost measured on this laptop** (Playwright 1.58.0, channel=chrome, headless, temp profile):

  | Step | Time |
  |---|---|
  | Import playwright | 0.13 s |
  | Driver start | 0.60 s |
  | `launch_persistent_context` + first page | 0.67 s |
  | Close | 0.17 s |
  | Whole process | **2.81 s** |
  | New context + page inside an already running browser | **0.22-0.27 s** |

  Not measured: the real 427-521 MB profiles, headed mode. — Local: launch_bench.py
- **Playwright documentation:**
  - "browsers do not allow launching multiple instances with the same User Data Directory", so one persistent-profile browser means one process.
  - `connect_over_cdp` "is significantly lower fidelity than the Playwright protocol connection" and Chromium-only.
  - `connect()` requires a matching Playwright major.minor version.
  - — [Playwright BrowserType (Python)](https://playwright.dev/python/docs/api/class-browsertype)
- **Contexts are cheap and isolated** (no shared cookies or cache). The recommended pattern is one browser per worker and a new context per task. — [Playwright browser contexts](https://playwright.dev/python/docs/browser-contexts)
- **No benchmarks found.** Search found no published numbers comparing `connect_over_cdp` with a fresh launch. Cloudflare's "reuse sessions removes cold start" applies to its hosted browsers, not local ones. — [Cloudflare reuse sessions](https://developers.cloudflare.com/browser-run/features/reuse-sessions/)
- **orjson holds the GIL for the whole call;** dumps about 10x faster, loads about 2x faster. — [orjson](https://github.com/ijl/orjson)
- **SQLite WAL:** concurrent readers plus one writer; keep writes short; `BEGIN IMMEDIATE`; WAL growth with long readers. — [SQLite WAL](https://www.sqlite.org/wal.html)
- **FastAPI SSE:** native since 0.135.0 (installed: 0.141.1). — [FastAPI SSE tutorial](https://fastapi.tiangolo.com/tutorial/server-sent-events/)
- **Groq caching:** static first, dynamic last; cached tokens don't count toward limits. — [Groq prompt caching](https://console.groq.com/docs/prompt-caching)
- **Disk growth** (local; no rotation or retention code found for these):
  - Chrome profiles total 0.97 GB.
  - `logs/lag.txt` 2.3 MB and growing.
  - `autoapply_steps.jsonl` 2.2 MB; `ai_usage.jsonl` 1.6 MB (re-read by any usage report).
  - failures/ 13 MB; site_shots/ 15 MB.
  - logs/ holds 15+ generations of `app_out*.log` / `app_err*.log` (6.2 MB total).
  - The archive's Nov 18 gz files are 10.2 MB + 8.0 MB.
  - — Local: du/ls

### Inferences
- **Ranked root-fix plan.** Gains are expected, not yet measured, except where a number above is a measurement.

  | # | Fix | Gain | Risk |
  |---|---|---|---|
  | 1 | **Shared AI budget/router + key split + prompt-prefix caching + logging cached_tokens** | Keeps apply page plans on Groq (2-4 s) instead of NVIDIA (~15 s): about 3-5x faster company-site runs on heavy days; fewer cloud 429 failures | Low-medium: prompt reorder must be re-tested with `scripts.test_portals` and `check_filter` |
  | 2 | **Verdict store hygiene** (archive unreferenced 91%, in-memory merge, compact orjson), then **SQLite WAL** for jobs, verdicts and marks, with a `list_rows` table | Per-event cost from about 0.3-2.5 s of GIL time + 15-30 MB I/O down to milliseconds; removes most event-loop stalls | Step 1 low; SQLite high (many readers, other processes), mitigated by a facade + dual-write |
  | 3 | **Memoise `decide()`** per (facts key, prefs mtime) and fix the `rejected=false` memo | List rebuild 0.45-2 s → about 0.1 s; the 2.8 s list request → about 0.1 s | Low |
  | 4 | **Event bus + one SSE stream**, replacing `live_loop`'s 5 s tick, the 20 s consumer poll, 3-4 UI polls and the 9 s list reload | Idle CPU about 5% → close to 0; no 1 MB reloads | Medium |
  | 5 | **Persistent site-apply worker**: one long-lived Python + Playwright + Chrome with the applybot profile, a job queue, a new page (or context) per job, recycled every N jobs or on crash | About 2.5-3 s per job measured (more with the real profile), no repeated profile load, simpler Stop | Medium: one stuck page must not block the queue, so keep the 12-min kill and recycle |
  | 6 | **Retention** | Disk bounded: rotate logs and lag.txt by size; cap the JSONL logs (or move them into SQLite tables with an index on `at`); site_shots/failures older than 14 days deleted; Chrome `--disk-cache-size` or periodic clearing of `Cache`/`Code Cache`/`GrShaderCache` in both profiles | Low |

- **Thread contention.** Python 3.13 here is the default GIL build. Regex-heavy key building (`visited.keys` cold 419 ms per 4,248 jobs, `strip_html` 393 ms, `decide` 350 ms) and JSON parsing all hold the GIL. So background work directly delays request handling. Free-threaded CPython or a separate worker process for the list builder are alternatives to making the work incremental, but incremental work is the simpler root fix.

### Gaps
- Startup cost with the real 427-521 MB profiles, headed, was not measured: launching them could disturb the owner's sessions.
- No authoritative source gives local Playwright launch-vs-reuse benchmarks; the 2.8 s figure is this laptop's measurement.
- Embedding-based dedupe was not evaluated: the cloud's 3-word-gram Jaccard reuse already covers repost detection cheaply, and no source compared the two for this case.
