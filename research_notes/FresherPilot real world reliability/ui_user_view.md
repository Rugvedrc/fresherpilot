# FresherPilot web UI: user-view audit (Nov 2026)

Method: read web/index.html and js/core.js, dashboard.js, jobs.js, apply.js, system.js (outreach.js and settings.js not read in depth); probed the running app read-only (/api/health, /api/pipeline, /api/autoapply, /api/status). No browser screenshots, so findings come from code and API shapes. External research was light (blogs and issues, no formal usability studies).

## Is there a clear single "Today" view, and where does the UI fail the owner?

### Takeaway
No. Home (dashboard.js) is a retrospective analytics page. Things the owner must act on (needs-you items, failures, fresh jobs) are spread over Jobs, Auto-apply and Control room. Failure reasons and one-click retry are mostly absent.

### Cited Findings
- Exception-first home screens show a short list of items needing attention now, sorted by severity then age, each linking to the exact record, with snooze/ack that persists — [GitHub issue (projects-monitor)](https://github.com/guibranco/projects-monitor/issues/1254). Issue-level source, not research.
- Every item in a "needs attention" queue should be something the user can act on today; Ramp's inbox is the cited example — [DesignRush roundup](https://www.designrush.com/agency/ui-ux-design/dashboard/trends/best-dashboard-design). Also: do not rely on colour alone for alerts. Blog-level source.
- Simplify adds an application automatically when its extension detects a submission, can suggest status changes from Gmail, and uses Applied/Screen/Interviewing/Offer columns with a per-application timeline — [Simplify blog](https://simplify.jobs/blog/best-job-application-trackers-2026) (vendor source). Huntr is Kanban plus pipeline metrics; Teal has a clipper plus per-job contacts/checklists — [pitchhired](https://pitchhired.com/blog/huntr-vs-teal), [resumly](https://www.resumly.ai/best/best-job-application-trackers). Sources disagree on which analytics are free vs paid.

First-party observations (code and API):
1. Home = analytics. dashboard.js renders a greeting ("N new matches are waiting"), 5 KPI tiles (Applied today, Last 7 days, Outreach, New matches, Interviews), 4 bar charts, funnel, recent applications. The `pipeline` API returns applied 634, interview 0, offer 0, rejected 0: outcomes are not tracked, so the Interviews tile is dead.
2. "New" is inflated and will not match Telegram. core.js `FP.newCount` = every non-rejected, unvisited job of any age (3-day hot window); it feeds the nav badge, the dashboard tile and the "New" chip (jobs.js `isNew`). Telegram only alerts jobs under ~30 h and after dedupe (`claims`).
3. Bug-like behaviour: jobs.js (~line 189, `data-open` handler) marks a job Applied as soon as the owner clicks "Open on <board>" (toast with Undo). Merely reading a post counts as an application, inflating Applied today / the 634 total and hiding the job from New.
4. Auto-apply page (apply.js): good "Waiting for you" card (Open tab / I applied / Let the bot continue / Skip) fed by `s.parked`, plus Now applying, Up next, Activity log with filter, chooser of approved jobs (175 "ready"). Gaps:
   - Failed and Skipped are numbers; per-job reason is only in the Activity filter and a collapsed "never auto-applied again" list. No Failed list with plain reason and Retry.
   - Company-site pipeline card (`siteCard`) shows counters and queue rows with only a status chip: no reason, no last step, no link to the open Chrome window, no retry, no input for an OTP or an owner answer (that exists only as the `site_cmd/<uid>.json` file mechanism).
   - Needs-you is split: extension `parked` vs site `needs_you` counter. Two vocabularies ("Set aside", "Waiting for you", "Needs you").
   - Only the Jobs nav item has a badge. Needs-you, failures, and "extension not answering" (the latter lives only in Control room `flow()`) are invisible unless the owner opens that page.
   - Pre-flight closed-job skips (historically 44% of skips) appear only in a transient toast.
5. Jobs page: strong list/detail layout, quick chips, keyboard shortcuts, "Why kept" AI verdict. Issues: many jargon chips per card ("Lists 3+ yrs · skilled freshers OK", "Stretch · asks 1 yr", "1 yr · internships count"); the job has no application state beyond a checkmark (no "bot failed: reason", no timeline); no "Alerted on Telegram HH:MM" marker to reconcile with the phone.
6. Control room (system.js) is developer-facing (5-node pipeline, token meters per model, filter reasons). Useful for debugging; wrong place for health warnings the owner must see.
7. Empty/error states are mostly good (skeletons, Retry on dashboard failure, empty-list messages). Speed is healthy (memoized gzipped slim list).
8. Three populations with no explanation: "Ready 175" (approved, never applied, any age), "New" (unvisited, any age), Telegram alerts (fresh and deduped). Telegram /dashboard counts every applied job; web Applied includes Open-click auto-marks.

### Inferences
- The largest trust problem is the Open-marks-Applied behaviour plus unreconciled counts: 634 applied with 0 replies cannot be verified by the owner.
- The product promise (fresh job within minutes, one click, know what happened) needs one ordered action list, not charts.

### Gaps
- No live screenshots or mobile verification; findings are from code and API shape.
- outreach.js and settings.js not audited in depth.
- No primary usability research on job-tracker dashboards found.
- Not verified how failure reasons read in Activity log text, or whether Telegram messages the owner when a site run needs an OTP/answer.

## Proposed Today view (what is missing)

### Takeaway
Make Today the default route: Needs you, Running now, Fresh jobs to apply, Failed (retry), then a thin health/stat strip. Move charts to a Stats tab.

### Cited Findings
- Pattern support: exception-first, severity-then-age ordering, each item links to its exact record, only actionable items in the queue — see the GitHub issue and DesignRush sources above.

### Inferences
1. Needs you (top, count in nav badge): merge extension `parked` + site `needs_you` + login/OTP waits + system faults (extension stale or silent, AI keys exhausted or paused, cloud sync stale). Each row: company, title, reason in plain words ("Taleo wants the code emailed to you", "Question: current employer?"), inline input for code/answer, buttons Open window / I applied / Skip.
2. Running now: one card for either pipeline: job, step ("Filling education 2/3"), elapsed, batch progress, Pause/Stop. Source: `/api/autoapply` (`current`, `waiting`, `site.current`).
3. Fresh to apply: jobs seen in the last 24 h, approved, not visited, same filter as Telegram alerts, top 5-10 with fit chip, apply mode (Easy / Company site / Needs check from `route.classify`), Apply / Open / Not for me, "Apply all N easy" with preflight; show "Alerted 14:32".
4. Failed and skipped today grouped by reason (closed, Cloudflare, login needed, unknown question, daily limit) with Retry / Open manually / Never for this company.
5. Footer: Applied today, last 7 days, health dots (Sources, AI, Cloud, Extension).

### Gaps
- Backend does not yet expose per-job failure reasons or a retry endpoint in a UI-friendly shape (not verified in server.py; `scripts/apply_health` ranks codes from `autoapply_log.jsonl`).

## Prioritized changes (files and implementation notes)

### Takeaway
P0 = stop wrong data and add Today/Needs-you; P1 = failure reasons, retry, aligned numbers; P2 = polish. Rough effort: P0 and P1 items 0.5-1 day each.

### Cited Findings
(patterns as cited above)

### Inferences
- P0-1 Stop auto-marking Applied on Open. web/js/jobs.js `data-open` handler: call `FP.setVisited` only; add a "Did you apply?" prompt on tab refocus (visibilitychange) with Applied / Not yet / Not for me. Audit the 634 total against extension-confirmed entries in `autoapply_log.jsonl`; store `applied_via` (bot | manual | opened).
- P0-2 Today view. New web/js/today.js (or rewrite top of dashboard.js render), default route in core.js `ROUTES`; data from `/api/autoapply`, `/api/pipeline`, `FP.data.jobs` (first_seen < 24 h, status keep). Charts move to a Stats route.
- P0-3 Global attention badge and banner. core.js shell: `navAttn` = parked + site.needs_you + unretried failures + health faults (pattern of `navNew`); banner under header for extension stale/outdated (`ap.extension_seen_s`), AI paused (`rate.paused_until`), cloud sync stale (`cloud_sync.json`).
- P1-4 Failure reasons and retry. server.py: `GET /api/autoapply/failures?hours=24` (from `autoapply_log.jsonl`, `failures.py` codes, site ledger/memory) and `POST /api/autoapply/retry {uid}`; apply.js: plain-language reason map; `siteCard` rows show reason, last step, window link, retry; jobs.js detail shows "Application: failed, reason, Retry".
- P1-5 Needs-you input for company-site runs: UI field posting to a new `POST /api/autoapply/site/answer {uid, answers|code}` that writes `users/<id>/site_cmd/<uid>.json`; show the question text from site memory.
- P1-6 One definition of "New" (core.js `newCount`, jobs.js `isNew`, `new_matches` in fresherpilot/jobs/dashboard.py): fresh (< 30 h, same as cloud `alertTooOld`) and unvisited; show "Sent to Telegram: N"; rename "Ready 175" to "Approved, not applied (all ages)"; make Telegram /dashboard and web Applied share one source.
- P1-7 Unify vocabulary to "Needs you" and one run card for both pipelines (apply.js).
- P2-8 Hide dead tiles (Interviews/Offers = 0) until outcomes exist; optional Gmail-based status inference and Kanban-lite with timeline like Simplify/Huntr.
- P2-9 Declutter job cards: max 2 chips (apply mode plus one fit/experience chip); plain wording ("Says freshers OK"); details stay in the right pane.
- P2-10 Control room: rename "System (advanced)", put token meters behind a toggle; health dots go to Today.
- P2-11 Cold start: boot screen states "Loading your jobs (first load can take ~10 s)"; cold-storage banner only on Stats.
- P2-12 Mobile/Telegram: Today single-column with Needs you first; deep links `#/today?uid=` from Telegram "needs you" messages.

### Gaps
- Effort figures are rough estimates, not measured.
- Behaviour of fixes against the real extension/site runner not tested (read-only audit).
