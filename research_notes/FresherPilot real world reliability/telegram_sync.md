# Telegram alerts vs local FresherPilot app: state sync audit

(Read-only audit, Nov 19 2026. Code refs are in the repo at `C:\Users\RUGVED\Desktop\New folder (4)`. D1 was queried with 4 cheap SELECTs, windowed by `at`. No secrets printed.)

## Q1. Where does a job's state live, and where do the copies diverge?

### Takeaway
There are five stores with no shared id and no event log: Telegram message buttons, D1 `alerts.state`/`actions`/`applied`/`claims`, laptop `visited.json`, laptop `applications.json`, and `autoapply_log.jsonl`. Two sync paths exist (Telegram->app via `/api/actions`, app->Telegram via `/api/mark`), both cursor-based and lossy. The most visible symptoms (applied counts 53 vs 39 today; Telegram buttons never changing for app-side actions) are caused by concrete bugs below.

### Cited Findings (code and live data; all first-hand)

State locations:
- Telegram message: inline keyboard Applied/Seen/Not for me (`cloud/src/index.js:1243 buttons()`, `callback_data = "a|<uid>"`).
- D1 `alerts(uid PK, text, url, blog_url, source, state NULL|applied|seen|hidden|dup, at)`: no `message_id`, no job fingerprint keys (`cloud/schema.sql:24-29`).
- D1 `actions(n autoinc, uid, action, at)`: button taps only, 30-day retention, pulled by the laptop via `/api/actions?since=n`.
- D1 `applied(uid PK, at, title, company)`: created lazily by `ensureApplied()` (`index.js:1177`); feeds Telegram `/dashboard`.
- D1 `claims(k, at)`: loose fingerprints, 2-day TTL (`SHOWN_FOR`, index.js:1259; CLAUDE.md still says 30 days).
- Laptop `visited.json`: ~9.7k keys; each marked job stores 4 keys (uid, title|company, `fz:`, `ds:`) (`visited.py:149 mark`).
- Laptop `applications.json`: 634 entries, all status "applied"; written by the list UI, Telegram taps, auto-apply (`autoapply.py:660`) and site-apply (`site_apply.py:180`).
- Laptop `telegram_alerts.json` (sent uids + loose keys) and `cloud_sync.json` (cursors `jobs_since`, `actions_since`=362, `marks_at`, `applied_at`).

Transition paths:
1. Telegram tap -> cloud `onTelegram` (index.js:1404-1428): inserts `actions` + `applied`, sets `alerts.state`, edits that one message's markup. Laptop pulls it in `cloud_sync` (telegram_bot.py:394-408), now every ~40 s (`cloud_loop`, line 505; comment in CLAUDE.md saying 3 min is outdated).
2. App action (list "Mark applied", auto-apply, site-apply, visited) -> `applications.json`/`visited.json` -> `_push_marks` (telegram_bot.py:423) -> `POST /api/mark` -> `alerts.state` + `applied` row. This path never edits the Telegram message and never writes `actions`.
3. Laptop-originated alert -> `/api/notify` -> `sendAlert` (index.js:1269).

Divergences found (verified):
- **Applied today: app 53 vs Telegram 39.** I compared `applications.json` (applied_at since IST midnight) with D1 `applied` (at >= IST midnight). 14 local entries are not in D1 at all today; all 14 were created within a 2-minute burst at 07:05-07:06 UTC and D1 already has them with EARLIER dates (e.g. `LinkedIn:4486060373` at Nov 3-4, `Careers:sr:Bosch:...` Nov 8, `Indeed:60a5d476...` Nov 15). Cause: the one-time replay `actions_fix == 3` (telegram_bot.py:352-353) reset `actions_since` to 0 and re-applied every old tap; `set_application` stamps `applied_at = now()` for entries that were missing locally (applicant.py:952) instead of the tap's real time (`a["at"]` is available at telegram_bot.py:395). The app therefore counts old applications as today's. 0 cloud-only rows.
- **Telegram "Marked seen" vs app "reviewed".** `dashboard.py:39` counts every visited key not starting `tc:` (4 keys per job, plus `_loose_keys_v1` flag) as one reviewed job. Telegram `/dashboard` counts `COUNT(DISTINCT uid)` of `v` taps only (index.js:1470), ignoring app-side seen marks pushed via `/api/mark` (those only set `alerts.state`, no `actions` row).
- **Applied total differs by definition:** app `applied_total = len(apps)` (dashboard.py:78) counts every uid, including the second uid written for the same job (`telegram_bot.py:407` writes both the tapped id and `visited.uid(job)`), and any status; Telegram counts rows in `applied` per uid. Same job can count twice on both sides but by different amounts.
- **Opening a job marks it Applied in the web UI.** `web/js/jobs.js:189`: clicking "Open" calls `markApplied(j.uid)` for any non-rejected job without an application (an Undo toast exists, line 150). Those are pushed to Telegram as applied (`_push_marks`) and inflate both dashboards.
- **App-side actions never change old Telegram messages.** `/api/mark` only updates `alerts.state`; no `message_id` is stored, so the buttons stay Applied/Seen/Not for me. Result: alerts already applied in the app still look actionable (D1 last 48 h: 143 alerts state NULL, 72 applied, 35 seen, 65 dup).
- **Exact-uid matching only.** `/api/mark` updates `alerts WHERE uid = ?`. The app collapses duplicate copies (`_collapse_duplicates`) and visiting the representative marks only that copy's uid plus loose keys, but only uid-shaped keys are pushed (`_SOURCES` prefix filter, telegram_bot.py:437). If the alert was sent for another board's copy of the same job, Telegram keeps showing it unmarked. `alerts` stores no loose keys, so the cloud cannot resolve it.
- **Truncated callback ids.** `callback_data` is `.slice(0,64)` (index.js:1251, telegram_bot.py:224): 3 of 316 alerts in the last ~2 days have `uid` > 62 chars (Workday ids such as `Careers:wd:<tenant>:<long slug>`). Taps on these carry a truncated uid, so the join to `jobs` fails (no title/company) and the app falls to a stub job. Telegram counts 1-64 BYTES, so non-ASCII ids can exceed it even earlier.
- **No unmark propagation.** `visited.mark(False)` and `set_application(uid, None)` (undo) are never pushed; `/api/mark` has no "unapplied" op, and `INSERT OR IGNORE` into `applied` never updates `at`. Undoing in the app leaves Telegram's applied count and button state wrong forever.
- **Tap downgrade race.** `UPDATE alerts SET state=?` on a tap (index.js:1422) overwrites any state, so tapping Seen on a job already applied (via app push) downgrades it to seen; `/api/mark` is careful ("applied wins") but the tap path is not.
- **Cursor on timestamps.** `_push_marks` uses `ts > cursor` string comparison with cursors `marks_at`/`applied_at`. A mark whose timestamp is older than the cursor (replay, merge, restored file, race between threads doing read-modify-write on `applications.json`) is never sent. `visited.mark` uses `setdefault`, so re-marking never bumps the timestamp.
- **Titles lost for archived jobs.** `_push_marks` finds title/company only in `load_cache_shared()`; jobs moved to cold storage (3+ days old) are pushed with empty strings, so Telegram `/dashboard` cannot show them or flag priority companies (priority counts use `targetCompany(company)`).
- **Alert loss paths in `sendAlert` (index.js:1269-1283):** (a) the `claim()` is consumed before the `alerts_off`/chat check, so while alerts are paused the job's claim is burnt and it is never alerted; (b) the `alerts` row is inserted even when `tg()` returns `ok: false`, so a failed send is never retried (the "retry approved jobs without an alert row" logic cannot see it) and the claim stays held for 2 days.
- **Apply-mode label can differ.** Cloud `applyMode(j) = j.apply_mode || MODE_BY_SOURCE[source]` (index.js:1149) vs Python `route.classify` (board field -> link host -> board default). Laptop-originated alerts carry no `apply_mode` in `alerts`, so `/easy` and `/site` fall back to the source map.
- **Telegram webhook retries.** Telegram retries any non-2xx webhook call ([Bot API setWebhook](https://core.telegram.org/bots/api)); `onTelegram` has no `update_id` dedupe, so a retry re-inserts `actions` rows (harmless for DISTINCT counts, wrong for "applied" dashboards if ever counted by rows).

Live numbers (D1, IST today since 1795026600000): applied rows 39; alerts sent 103 (excl. dup); actions a=26, v=30; max action n = 362 = laptop cursor (taps are all pulled; Telegram->app is not the broken direction).

### Inferences
- The user-visible "out of sync" is dominated by: (1) app-side marks never updating Telegram messages, (2) app counting replayed/auto-marked jobs as applied today, (3) different definitions of "seen"/"applied" counts, (4) exact-uid matching across board copies.
- Taps are reliably pulled (cursor == max n) and arrive within ~40 s while the laptop runs, so the "3 minute delay" is no longer the main problem; the laptop being off is (no app->Telegram marks, and app marks created offline are only pushed at next sync).

### Gaps
- Did not inspect `web/js/core.js` `FP.setStatus` call chain end to end, or the cloud `dashboard.js` counts.
- Not verified why 3 alerts show state NULL while the app shows applied for specific uids (needs per-uid alias join).

## Q2. What is the source of truth today and what should it be? Minimal design

### Takeaway
Today the truth is split: Telegram-originated state lives in D1, app-originated state lives on the laptop, and each pushes snapshots with timestamp cursors. The cloud D1 should be the single ordered event log (append-only, idempotent), with the laptop and Telegram as projections; the laptop keeps working offline by queueing events locally.

### Cited Findings
- Outbox/inbox pattern: write the state change and the event in one local transaction, deliver at-least-once, dedupe at the consumer with a processed-events table keyed by an immutable event id under a unique constraint — [oneuptime blog on outbox duplicates](https://oneuptime.com/blog/post/2026-07-22-transactional-outbox-duplicate-events/view) and [Chris Richardson's pattern page](https://oreil.ly/sLfnp) (vendor/blog sources; the pattern itself is standard).
- D1 free plan: 50 queries per Worker invocation and `db.batch()` counts as ONE query against that limit — [Cloudflare D1 limits](https://developers.cloudflare.com/d1/platform/limits/). Free daily caps: 5 million rows read and 100,000 rows written, reset 00:00 UTC — [D1 pricing](https://developers.cloudflare.com/d1/platform/pricing/).
- `editMessageReplyMarkup` edits only the keyboard and needs `chat_id` + `message_id`; returns the Message on success — [Bot API method page](https://core.telegram.org/bots/api/methods/editmessagereplymarkup.md).
- Telegram: avoid more than 1 message/sec to one chat; ~30 msg/s overall broadcast — [Bots FAQ](https://core.telegram.org/bots/faq).
- `update_id` is unique and sequential, usable as webhook dedupe key — [Bot API](https://core.telegram.org/bots/api).

### Inferences (proposed minimal design)
1. One D1 table `events(n INTEGER PK AUTOINCREMENT, eid TEXT UNIQUE, job_key TEXT, kind TEXT /*applied|seen|hidden|unapplied|unseen*/, at INTEGER, origin TEXT /*tg|app|auto|site*/)`. `eid` = `tg:<update_id>` for taps, `app:<sha1(uid|kind|ts)>` for app events; `INSERT OR IGNORE` makes every writer idempotent (also fixes webhook retries and replays). `at` = real action time, never sync time.
2. `job_key` = one canonical fingerprint (the `fz:` loose key, falling back to uid), and `alert_keys(k, uid)` (or a JSON `keys` column on `alerts`) so any board copy maps to the alert. Derived state = last event per `job_key` by `n` with precedence rules (applied > seen; unapplied cancels). `alerts.state`, `applied` and dashboards become views/queries over `events`.
3. Store `alerts.message_id` (+ chat id) at send time. A reconcile step (in the existing one-minute cron, <= 5 edits per tick, within the ~1 msg/s guideline) calls `editMessageReplyMarkup` for alerts whose derived state differs from the `rendered_state` column, then updates it. Treat "message is not modified" as success (not documented on the Bot API pages I could fetch; behavior known from MTProto docs and libraries, so unverified for Bot API). Re-render `callback_data` as a short id (`a|<alert n>`, a few bytes) resolved server-side, killing the 64-byte truncation bug.
4. Laptop: keep `/api/actions` pull but pull from `events?since=n` for everything (including other origins), and push a local outbox (`outbox.jsonl`: eid, key, kind, at) that is replayed until the cloud acknowledges (works offline, order irrelevant because eids are idempotent). Cursor by server `n`, not timestamps.
5. Push instead of poll where cheap: the laptop already long-polls the extension; adding a Worker->laptop push is not possible (laptop behind NAT) without a tunnel, so keep a 40 s poll but make it a cheap `SELECT ... WHERE n > ?` (indexed PK, 0 rows typical = ~0 reads). Telegram->Worker is already push (webhook).
6. Dashboards: both compute from the same definition: distinct `job_key` applied in IST day, using event `at`. Remove "opening marks applied" in `jobs.js:189` (or record it as `opened`, not `applied`).
7. D1 budget: events are small (a few hundred rows/day); reconcile edits only touch rows whose state changed, so reads stay far below the 5M/day cap and writes far below 100k/day. Batch writes use one subrequest.

### Gaps
- Telegram's documented edit limits and the exact `retry_after` behavior were not on the pages I could retrieve (FAQ lacks them; the main Bot API page was too large to read fully).
- No source found on whether a single batch has a max statement count on the free plan (limits page silent).

## Q3. Concrete bugs with file:line and fix

### Takeaway
Nine concrete bugs; the first three explain most of the visible drift.

### Cited Findings (first-hand code references)
1. `fresherpilot/outreach/telegram_bot.py:352-353, 404-408` + `fresherpilot/apply/applicant.py:946-954`: replayed taps stamp `applied_at = now`. Fix: give `set_application` an optional `at`, pass `datetime.fromtimestamp(a["at"]/1000, utc)` for taps; for the 14 wrongly dated entries today, reset their `applied_at` from D1 `applied.at`. Also write only one uid (the alert's), not both.
2. `web/js/jobs.js:189`: "open" marks job applied. Fix: mark visited only (`FP.setVisited`), or require an explicit "Applied" action; keep the auto-apply path as the only auto-mark.
3. `fresherpilot/jobs/dashboard.py:39`: `reviewed` counts keys, not jobs. Fix: count only uid-prefixed keys (`key.split(":")[0] in _SOURCES`) or dedupe by `fz:`; match Telegram's "seen" by also writing `actions`/events for app seen marks.
4. `cloud/src/index.js:1251` and `telegram_bot.py:224`: `callback_data` truncated at 64 chars (limit is 64 BYTES, [Bot API](https://core.telegram.org/bots/api/types/inlinekeyboardbutton.md)). Fix: store the uid server-side, send `a|<alerts.rowid>`.
5. `cloud/src/index.js:1269-1283` `sendAlert`: insert the `alerts` row only if `r.ok` (else leave for retry), and check `alerts_off` before `claim()`. Also store `message_id` from `r.result.message_id`.
6. `cloud/src/index.js:1422`: tap handler overwrites state; use `WHERE uid=? AND (state IS NULL OR state='seen')` for `v`, never overwrite `applied` with `seen`/`hidden`.
7. `cloud/src/index.js:1783-1797` `/api/mark`: only exact uid, no unapply, no message edit. Fix: accept `keys` and match through `alert_keys`; add `kind:"unapplied"` (`DELETE FROM applied`); enqueue a message edit.
8. `fresherpilot/outreach/telegram_bot.py:423-471` `_push_marks`: timestamp cursors lose backdated marks; archived jobs lose title/company. Fix: outbox with ack (see Q2), look titles up in the archive (`archive.search`) or keep title/company in `applications.json` at mark time.
9. `cloud/src/index.js:1404` `onTelegram`: no `update_id` dedupe. Fix: `eid = "tg:" + update.update_id` into the idempotent `events` table.
- Docs drift: CLAUDE.md says cloud_sync every 3 min and claims shown for 30 days; code is 40 s (`telegram_bot.py:505`) and 2 days (`index.js:1259`).

### Inferences
- After fix 1 (re-date the 14 entries) the app's "applied today" should drop from 53 to ~39 and match Telegram, assuming no other replay entries; fix 2 will stop further inflation.

### Gaps
- Did not test fixes (read-only audit); the effect size of fix 2 (opens auto-marked as applied) is unmeasured because `applications.json` has no field recording how a mark was created (439 of 634 have an empty note).

## Q4. Web research: patterns and Telegram API limits

### Takeaway
The standard answer is at-least-once delivery plus idempotent consumers keyed by stable event ids; Telegram supports editing only the reply markup of an already sent message, with a ~1 msg/s per-chat guideline and 64-byte callback payloads.

### Cited Findings
- Outbox + inbox: events written in the same transaction as the state change, relay at-least-once, consumers dedupe with a unique (consumer, event id) table; ids must be immutable — [oneuptime](https://oneuptime.com/blog/post/2026-07-22-transactional-outbox-duplicate-events/view), [Richardson/oreil.ly](https://oreil.ly/sLfnp).
- `callback_data` 1-64 bytes; larger values cause `Button_data_invalid`; the usual workaround is storing the payload server-side and sending a short id — [InlineKeyboardButton](https://core.telegram.org/bots/api/types/inlinekeyboardbutton.md), discussions via [python-telegram-bot](https://docs.python-telegram-bot.org/en/stable/telegram.inlinekeyboardbutton.html).
- `editMessageReplyMarkup`: "Use this method to edit only the reply markup of messages"; params chat_id, message_id, reply_markup; returns the edited Message — [method page](https://core.telegram.org/bots/api/methods/editmessagereplymarkup.md).
- `answerCallbackQuery` shows a notification or alert at the top of the chat; `cache_time` default 0 — [method page](https://core.telegram.org/bots/api/methods/answercallbackquery.md).
- Limits: single chat about 1 message/second, groups 20/min, free broadcast about 30/s, exceeding leads to 429 — [Bots FAQ](https://core.telegram.org/bots/faq).
- Webhook: non-2xx responses are retried "a reasonable amount of attempts"; `update_id` unique and increasing — [Bot API](https://core.telegram.org/bots/api).
- Cloudflare D1 free plan: 50 queries/invocation, batch = 1 query; 5M rows read, 100k rows written per day — [limits](https://developers.cloudflare.com/d1/platform/limits/), [pricing](https://developers.cloudflare.com/d1/platform/pricing/).

### Inferences
- Message edit on state change is feasible on the free plan: a few edits per cron tick stays inside Telegram's per-chat rate guidance and the Worker's 40-45 subrequest budget.

### Gaps
- No primary source fetched for the 48-hour editing restriction (applies to some edit methods; not confirmed for reply markup), the "message is not modified" Bot API error text, or the 429 `retry_after` field. No offline-first sync (CRDT/last-writer-wins) source was fetched; the design above relies on the outbox/inbox sources only.
