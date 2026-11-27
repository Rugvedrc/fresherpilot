# FresherPilot real-world reliability: why "tested and passing" fails live, and how to close the gap

Evidence base: users/<id>/autoapply_log.jsonl (1,124 rows, 2026-10-27 to 11-18), autoapply_steps.jsonl (2,224 rows), site_memory (31 files), site_ledger.json, scripts.apply_health output, run_lseg.txt, logs_ui_test.txt, logs/*, logs/lag.txt, tests/, docs/HISTORY.md. No personal values quoted.

## Q1. Top real failure causes (counts from the logs)

### Takeaway
Most "failures" are job state (closed postings) and portal-specific form quirks that no mock ever contained; the system has almost no error logging for the server/sync side, so only apply failures are countable.

### Cited Findings (all local evidence)
- scripts.apply_health, failure codes over the whole auto-apply log: closed_posting 211, other 87, needs_human 41, user_skipped 39, limit_reached 28 (LinkedIn Easy Apply daily cap), button_not_found 27, auth_required 25, page_error 23, validation_loop 16, too_many_steps 15, stuck_timeout 13, wrong_page 8, already_applied 7, captcha 5. Outcomes: applied 213, skipped 461, failed 31, parked 53, start 111.
- Top 10 causes, ranked:
  1. Closed/expired posting (211 coded; 143 log rows "no longer accepting"; LinkedIn jobs posted hours ago often already closed). Mocks always have an open job.
  2. Portal field not settable: site_memory cba_test (Workday, CBA) "could not be set to 'No'" repeated 27 times for one yes/no combobox; also "Type to Add Skills" 'could not be set'. Custom Workday comboboxes differ from native selects in the mock.
  3. Date/validation loops: LinkedIn-sourced Workday job (LSEG) "Error-From required" 8x and "Enter a date between..." 7x; Taleo (UHG) mandatory questions 5+5, "Errors occurred on this page" 3+2; Greenhouse-style "Please enter all required fields" 8+4; Indeed/Greenhouse EEO "Veteran Status*", "Please identify your race" errors.
  4. Browser/tab lifecycle in the extension: "Frame with ID N is showing error page" 7, "Frame was removed" 4, "No tab with id" 2, "Couldn't read the page (it kept reloading)" 3, "No current window", "Tabs cannot be edited right now": about 20 rows of 31 failed.
  5. Runner killed/closed: "no result within N minutes (killed)" 5; "Page.wait_for_timeout: Target page, context or browser has been closed" 5 (run_lseg.txt final RESULT: failed at 220 s right after a Workday Voluntary Disclosures page looped 3x on the certification checkbox).
  6. Checkbox refused by own safety rule: run_lseg.txt, "certify" checkbox dropped 3 turns running ("the resume does not support ticking this" / "required fields still empty"); the skills-from-resume rule was applied to a legal certification box. A guard written for one case broke another real page.
  7. Slow rendering: run_lseg.txt and cba logs show "page looks empty (still loading)" ~20 times per run; cba_run.log reached 543 s; 12 consecutive cba_run1..12 logs for ONE job = repeated live debugging; "page became already_applied while waiting" (cba_final2): earlier attempt had in fact submitted.
  8. Auth/sign-in: auth_required 25, parked "needs you to sign in" 3+, reCAPTCHA 2+, Taleo/Workday logins ledger shows 6 sign-in attempts logged in one day (ledger exists because failed logins lock accounts).
  9. Stuck/no-progress: "no progress: same step repeated" 16, "too many steps" 15, "chosen button disappeared" 9, "Took over N min (stuck page?)" 6.
  10. Missing facts: cba_run6 RESULT needs_you "Needs a fact I don't have" (phone with country code wanted); "refused: ... known=True but value ''" in LSEG (AI knew the field but gave empty value, 0.17/0.18 dropped).
- Server/sync side: logs/lag.txt has 26 event-loop stall dumps (max 4.6 s; stacks show job_key/_pack in server.py and imaplib fetch in applybot/mailwatch.py on the same process). logs/e2e.log: 2x jobspy Indeed DNS/Max-retries errors, 1x "[failover] cloud down (500)". app_out*/app_err* logs are 99% HTTP access lines; app_err8/app_today.err/app_claude.err are 3-4 lines each. ai_usage.jsonl records no failures at all (no error/ok field: keys are at, step, model, in, out, reasoning, total, key), so AI 429/timeouts are invisible post hoc. logs_ui_err.txt = just uvicorn startup; logs_ui_test.txt = ~100 lines of long-poll access logs (nothing diagnostic).
- Test inventory: tests/ has only 2 unit tests (test_applybot_classify 29 lines, test_otp_detect 40 lines), 2 JSON fixtures of DOM structure (not full pages), scripts/test_route (hand cases + back-test), scripts/check_filter (45 live AI cases). Nothing exercises submit flows on recorded pages.
- Screenshots exist but sparse: users/<id>/site_shots has 3 PNGs total (for 31 memories, ~100+ failed/needs_you attempts); no DOM dump saved.

### Inferences
- Roughly 40% of auto-apply "problems" are job state (not bugs) and should be a separate class with no alarm; the rest are 6-8 recurring portal interaction bugs (combobox set, date fields, EEO required, spinner timing, checkbox rule).
- "other" (87) is the biggest unlabeled bucket: detail text comes from the AI's free-form message, so the taxonomy is blind there.

### Gaps
- Fetch/AI/sync failure counts cannot be derived: no structured error log. Cloud D1 `state` (src_err) was not queried (read-only constraint, remote).

## Q2. Why mocks pass and real runs fail (systematic differences)

### Takeaway
Mocks model the happy structure of a form; real portals differ in timing, element identity, state, and data. Each difference below has a concrete instance in the logs.

### Cited Findings
- Timing/async rendering: Workday pages show an empty/spinner shell for 5-60 s ("page looks empty", "page still busy (spinner)"); engine needed fixes (spinner wait up to 150 s, per HISTORY/CLAUDE.md). Mock forms render instantly.
- Dynamic/duplicate IDs and cloned blocks: repeatable Workday/Taleo sections copy `data-fp`; fixed late (snap.py unique ids). Obfuscated LinkedIn classes (tests/fixtures/linkedin_easy_apply_structure.json).
- Custom widgets: Workday comboboxes, "Type to Add Skills" typeahead, Taleo month/year selects named only Month/Year, non-breaking hyphens in labels; mocks use native inputs.
- Iframes/shadow DOM/dialogs: Wellfound empty `[role=dialog]` wrapper, LinkedIn `<dialog>` plus a second "Save this application?" dialog, Greenhouse/Indeed iframes; extension "Frame with ID N" errors.
- Bot checks: Indeed viewjob = Cloudflare "verify you are human"; SmartRecruiters = "Access is temporarily restricted" to headless Chromium; Wellfound DataDome (blocked in headless, fine in owner's Chrome); reCAPTCHA parked. Mocks have none.
- Login/account state: portals need account creation, OTP/MFA mails, temp access codes; failed logins lock accounts (ledger limits). Saved sessions expire (12 h). Repeat runs hit "already applied" because earlier attempts silently succeeded.
- Rate limits/job state: LinkedIn Easy Apply daily limit (28 skips), closed postings, Groq 8k tokens/min and NVIDIA ~10 req/min (CLAUDE.md), D1 5M-read/day limit hit Nov 5.
- Environment: Windows + real Chrome profile + MV3 extension: tab lifecycle errors, Chrome dropped alarms after reboot, extension copy not updated until manually reloaded, localhost resolves to ::1 (2 s per request until server bound both loopbacks), single process running server + IMAP watcher + JSON packing (lag stalls up to 4.6 s).
- Process: tests are "dry mock + one live debugging session"; cba_run1..12 logs show the live site was the test bed. A fix tuned to one page (skills-need-resume-support rule) regressed on another (certification checkbox) because no regression set holds both.
- Data quality: see Q4.

### Inferences
- Best prediction: failures come where (a) the real page state was never recorded, (b) a rule was added without a replay of earlier pages.

### Gaps
- No proportion split between "site changed" vs "our bug" exists, because failure causes are not tagged at capture time.

## Q3. Plan: capture bundle, canaries, readiness page

### Takeaway
Record real failures as replayable bundles, replay them in CI, run scheduled dry-run canaries on public pages, and show per-component last-real-success on one page. Industry practice supports each piece.

### Cited Findings (external)
- Playwright records a HAR and replays it: `routeFromHAR` with `update` records, without it replays; `notFound: 'abort'` makes unmatched requests fail; scope by URL pattern; strip sensitive data before committing; keep some live tests to catch drift; browser-only (not Node-side fetches) — [Playwright mock docs](https://playwright.dev/python/docs/mock), [Steve Kinney HAR course](https://stevekinney.com/courses/self-testing-ai-agents/recording-hars-for-network-isolation), [qaskills](https://qaskills.sh/blog/playwright-network-har-replay-testing), [DEV Community](https://dev.to/asmyshlyaev177/testing-nextjs-ssr-with-playwright-record-real-responses-instead-of-writing-mocks-fk5)
- `trace: 'retain-on-failure'` plus `screenshot: 'only-on-failure'` keeps artifacts only for failed runs; view with `playwright show-trace` — [Momentic](https://join.momentic.ai/resources/the-ultimate-guide-to-the-playwright-trace-viewer-for-flawless-debugging), [TestDino](https://docs.testdino.com/guides/debug-playwright-failures/visual-evidence), [DEV](https://dev.to/sshhfaiz/the-playwright-playbook-part-6-debugging-like-a-pro-trace-viewer-inspector-vs-code-32li); "failure dossier" idea (what a red build needs) — [Steve Kinney](https://stevekinney.com/courses/self-testing-ai-agents/failure-dossiers-what-agents-actually-need-from-a-red-build) (content not fully read).
- Synthetic monitoring: canaries drive headless Chrome through a flow with screenshots per step ([Checkly](https://www.checklyhq.com/product/synthetic-monitoring/), CloudWatch canaries per search summary); suite-level alerting (alert when a meaningful share fails) reduces noise ([Datadog](https://www.datadoghq.com/products/digital-experience/synthetic-monitoring/)); production tests can cause side effects in third-party services ([USENIX](https://www.usenix.org/node/304709)) — vendor pages are marketing; USENIX more neutral.
- Failure taxonomy research: WebSuite argues benchmarks only score pass/fail and proposes tracing failure to a specific action type (operational / navigational / informational) — [arXiv 2406.01623](https://arxiv.org/abs/2406.01623). I found no reliable source documenting how commercial auto-apply products structure their regression suites (not public).

### Proposed implementation (own design, minimal)
1. Failure bundle: `github_reader/applybot/bundle.py` with `save_bundle(run, code, detail)`; called from `engine.Run` on any status in {failed, needs_you, stuck, loop} and from extension reports. Writes `users/<id>/failures/<YYYYMMDD-HHMMSS>_<uid>/` containing `shot.png` (page.screenshot full_page), `dom.html` (page.content(), with value attributes stripped by regex so typed values are not saved), `snap.json` (the existing snap.py output with ids), `steps.json` (last 25 history lines), `meta.json` (code from a closed enum, host, url without query, engine version, extension version, timings, ai calls). Also set Playwright `context.tracing.start(...)` and keep `trace.zip` only on failure. Retention 30 days / 200 MB. Server: `GET /api/failures` (list) and `GET /api/failures/<id>/<file>`; a "Failures" table in `web/js/system.js` (code, host, age, thumbnail, button "copy as fixture"). Failure code enum extends `failures.py` so "other" is split: closed, auth, captcha, widget_unset, validation_loop, timeout, browser_closed, ai_refused, missing_fact.
2. Fixture promotion: `scripts/promote_failure.py <id>` copies `dom.html` + `snap.json` to `tests/fixtures/real/<host>_<code>.json`; `tests/test_replay_fixtures.py` loads each snap into `classify.classify` and `plan.check_plan` and asserts the expected state (e.g. certification checkbox must be tickable). HAR: for portals capture `page.context.route_from_har(path, update=True)` in canary mode only, committed after redaction, replayed with `not_found="abort"`.
3. Canary: `scripts/canary.py` (+ GitHub Actions `canary.yml`, nightly cron and `workflow_dispatch`, plus a local `python -m scripts.canary --site workday`) reading `tests/canary_urls.json` (2-3 public job pages per platform: Greenhouse, Lever, Ashby, Workday, Taleo, LinkedIn guest page, Naukri, Internshala). Always dry-run: classify page, find apply button, open the form, snap fields, run `plan` against the owner-less test profile, never press Submit (reuse `apply_dry`). Records `{site, ts, ok, code, ms, shot}` into `users/<id>/canary.jsonl`, saves a failure bundle on failure, Telegram message only when >= 2 of a site's last 3 runs fail (suite-level alert). Sites that block headless (SmartRecruiters, Indeed) are marked `expected: blocked` so a change to "open" is also reported.
4. Readiness page: `web/js/readiness.js` route `#/readiness`, API `GET /api/readiness`. One row per component with `last_success`, `last_failure`, `last_code`, 7-day success rate, status = green (< 1.5x interval) / amber / red. Components and where the timestamp comes from: LinkedIn/Indeed/Naukri/Telegram/Internshala readers (`live_state.json`, cloud `src_ok`), cloud_sync (`cloud_sync.json`), AI check per provider (add `ok`/`error` fields to ai_usage.jsonl rows), Telegram alerts (`telegram_alerts.json`), extension heartbeat (`ext_seen_s`), Gmail/IMAP watcher (add last-poll timestamp), auto-apply per board (autoapply_log applied events), site runner per ATS (`site_memory` + canary.jsonl), profile completeness check (Q4), archive job. Persist in `users/<id>/health.jsonl` via a tiny `fresherpilot/core/health.py` `ok(component)` / `fail(component, code, detail)` called at each step's end; lag/imap stalls also logged there.
5. Cheap wins: record in ai_usage.jsonl the status code/exception; log exceptions in readers with `logging` to `logs/errors.jsonl` instead of print; move IMAP watcher off the server's event-loop thread or time-box it; a "last real success" per board gates the "tested" label in docs.

### Inferences
- Because captured DOM/snap are the unit the engine already reasons over (`snap.py`), replaying snapshots is cheaper and safer than full HAR replay for most bugs; HAR is useful for Workday timing/spinner issues.
- Nightly canaries run from GitHub runners will see different bot blocking than the owner's Windows Chrome; keep a local canary mode too.

### Gaps
- No primary source found on commercial auto-apply products' internal regression suites. Checkly/Datadog claims are vendor material. Retention sizes and thresholds above are my suggestions, not sourced.

## Q4. Profile data quality (users/54502d27b483/applicant_profile.json; field names only)

### Takeaway
Profile is mostly complete; gaps are few but map to real failures (country-code phone, missing current company, thin custom answers, empty CGPA entries).

### Cited Findings
- Empty: `links.leetcode`; `education[1].cgpa`; `education[2].field`; `education[2].cgpa`; `job_preferences.current_company`.
- `personal.phone` is 10 digits with no +91/country prefix; `phone_country_code` is present. cba_run6 ended "Needs a fact I don't have" with a +91-style phone, so portals asking one combined international number or a country-code dropdown mismatch the stored format.
- `custom_answers` holds only 1 entry (essay/screening answers get AI-generated each time; unknown required ones -> AI or ask_owner).
- Resume: `resume_file` is a relative path and the file exists under the user dir (PDF, plus an `.old-2026-11-17` copy). Relative path works only if the runner's cwd/user dir resolution is right (Windows, spawned scripts).
- Present (set): all personal keys, job_preferences other than current_company, diversity answers, 3 experience entries with start/end month/year, education start months (some derived from resume with owner approval).
- Date mismatch hazard: internship end date was set as "08/2026" in an alternative form; Workday and LinkedIn date fields rejected ranges ("Enter a date between...") repeatedly, so date semantics (current job end, graduation, available_from) need per-portal validation.

### Inferences
- Add a profile "linter" (readiness row): E.164 phone variants (+91 prefix, 10-digit, with/without space), required-by-ATS fields (current company or "Fresher/Student" text, notice period, CGPA scale), resume path absolute and openable, PDF size < 5 MB, no empty fields for the 40 most common questions in answerbank.

### Gaps
- Did not verify field acceptance on each portal; no personal values were read into this note.
