# Why Playwright auto-apply bots work on mock portals but stall on real ATS portals (Workday first), and code-level fixes for FresherPilot

Scope: web research (thin: Workday-specific technical writing is mostly in GitHub issues/PRs, not docs) plus a read-only audit of `github_reader/applybot/` (snap.py, classify.py, plan.py, engine.py, actions.py, understand.py) as of Nov 19 2026. No project files were changed, nothing was submitted.

## Workday specifics: selectors, sign-in, My Information/Experience, dropdowns, dates, transitions, bot detection

### Takeaway
Workday is the one ATS where `data-automation-id` is the stable hook (ids like `input-14` are dynamic), but several automation ids are REPEATED (notably `searchBox`) so every selector must be scoped to its `formField-*` container; dropdowns are click-to-open prompt popups whose options live in `promptOption`/`promptLeafNode`, not in a `<select>`. Working open-source bots are label-driven, scope to the form-field block, verify result chips/pills after each pick, and treat account creation + email verification as a separate flow. No reliable public source documents Workday's bot detection.

### Cited Findings
- Workday markup: Nexthink's Workday guide recommends `data-automation-id`, `data-uxi-element-id` and `data-uxi-widget-type` as stable attributes and says to ignore ids starting with `wd-` and generated class names. — [Nexthink docs](https://docs.nexthink.com/platform/user-guide/adopt/guide-creation-and-management-from-nexthink-applications/configuring-adoption-settings/use-case-element-selectors-for-workday)
- Workday inputs often have no `name`; dynamic ids like `input-14` break name/id lookups; one jobbot issue proposes the order `data-automation-id` -> `id` -> `name`. — [jobbot issue #92](https://github.com/ljofreflor/jobbot/issues/92), [jobbot issue #217](https://github.com/ljofreflor/jobbot/issues/217)
- Workday REPEATS `data-automation-id="searchBox"` on every prompt; a selector built on it matched the first box (the phone-country-code pill), so "How did you hear about us" offered `India (+91)`. Fix: scope to the owning `formField-*` (e.g. `formField-source`); ignore `selectedItemList`/selected pills when collecting options; do not climb out of the field into a sibling prompt; if clicking the search box shows no options, click the prompt ICON, then read `promptOption` and `promptLeafNode` rows; treat a visible pill as that prompt's own value. — [Auto-Fill PR #101](https://github.com/VK-TECH-LABS/Auto-Fill/pull/101)
- A Playwright Workday driver (B44ken/apply-automation) handles two Workday UI generations (new `formField-*`, classic `formRow`), multiselect hierarchically (category -> leaf, verified by chips), walks My Information -> My Experience -> Application Questions -> Voluntary Disclosures -> Review -> Submit, saves the generated password to a vault ONLY after create-account is verified to have advanced, detects the create form structurally (a verify-password field present), reads a verification code from Gmail or prompts for it ("most Workday tenants skip the code step"), uses a rules engine of standing answers, and ends with exit codes (0 submitted, 2 unavailable, 3 blocked, 4 needs human, 5 error); CAPTCHA pauses for the human. — [B44ken/apply-automation](https://github.com/B44ken/apply-automation)
- A Workday userscript auto-filler uses: `panelSetAddButton` (Add job/education/language), `promptOption` (options matched by text, skipping those inside `selectedItem`), `selectWidget`, `data-automation-activepopup`, id substrings `jobHistoryTitle`, `dateSectionMonth`, `dateSectionYear`, `currentlyWorkHere`, `schoolName`, `schoolDegrees`, `fieldOfStudy`, `skills`; dates by typing digits with key events; waits are fixed delays (100-1500 ms) and offsets assume fixed field order (fragile, its own weak point). — [Greasy Fork script](https://greasyfork.org/en/scripts/546475-job-application-auto-filler-workday/code)
- Workday is per-employer: each employer has its own candidate database and no shared profile; resume parsing often gets dates/company/title wrong, so parsed fields must be reviewed after upload. — [FastApply article (promotional, treat with caution)](https://dev.to/fastapply/how-to-beat-workday-applications-in-2026-the-ats-everyone-hates-and-how-to-auto-fill-it-36n6)
- Login lockout: Workday locks an account for 30 minutes after 5 wrong passwords (employee-side, NVIDIA careers thread; likely similar for candidate accounts, unconfirmed). — [NVIDIA forum](https://forums.developer.nvidia.com/t/nvidia-careers-workday-login-blocked-after-multiple-unsuccessful-attempts-to-reset-password/345779)

### Inferences
- The project's own earlier "Access is temporarily restricted" on SmartRecruiters and Cloudflare on Indeed show IP/headless fingerprint blocks are real on some ATSs; for Workday no source was found, so assume tenant-by-tenant variation and log it.
- The existing `ledger` (2 sign-ins/24 h) is consistent with the lockout finding.
- Because Workday repeats ids, the project's `data-fp` stamping (unique per element per snapshot) is the right idea, but labels/containers must be derived from the `formField-*` block (snap.py already does this at line 46).

### Gaps
- No public documentation of Workday date spinbutton behaviour, "My Experience" Add-block ids, resume-parse step timing, or bot-detection signals; found only the userscript patterns above. These must be learned from live dry runs.
- No source on session/tenant quirks (cookies, `wd1`/`wd3`/`wd5` hosts, locale redirects) beyond per-employer accounts.

## Generic "stuck" failure modes, no-progress detection and recovery

### Takeaway
Real-portal stalls come from (1) repeated/ambiguous ids and options read from the wrong popup, (2) timing: SPAs that never go idle and spinners, (3) fixed-delay or fixed-index logic, (4) value-not-committed (React/controlled inputs), (5) required fields invisible to the snapshot. Reliable bots verify the OUTCOME of each action (pill/chip/value read-back) and exit with a typed reason rather than loop.

### Cited Findings
- Stale/wrong popup options and repeated ids: see PR #101 above (scoping, ignoring selected pills, open-icon fallback). — [Auto-Fill PR #101](https://github.com/VK-TECH-LABS/Auto-Fill/pull/101)
- Userscript sets `element.value` directly without the native value setter, which React may ignore; no DOM-ready check after "Add" clicks (fixed 500 ms) — examples of what NOT to do. — [Greasy Fork script](https://greasyfork.org/en/scripts/546475-job-application-auto-filler-workday/code)
- Stagehand docs recommend retry with backoff, longer timeouts, waiting for page load and `observe()` to confirm an element exists before `act`; handles iframes/shadow DOM automatically. — [Stagehand act docs](https://docs.stagehand.dev/v3/basics/act)
- Typed outcome codes (submitted / unavailable / blocked / needs human / error) and screenshots on ambiguous post-submit state are used by the Workday driver. — [B44ken/apply-automation](https://github.com/B44ken/apply-automation)

### Inferences
- Detection that works: fingerprint of (url, headings, field ids+values, buttons, error count) unchanged after an action = no progress (the project's `state_key` already does this); add "value read-back failed" and "error text unchanged" as separate signals, and cap per-page attempts independent of the AI.
- Recovery that works: refresh the snapshot, re-read options from the specific popup, try a different input method (click vs type vs keyboard), and only then escalate to needs_you with screenshot + snapshot dump.

### Gaps
- No quantitative source on Workday failure rates per cause.

## Is "AI picks actions from a snapshot" sound? What browser-use, Skyvern, Stagehand do

### Takeaway
The design (ids on elements, batch plan, validation outside the AI, memory) is sound and close to current practice; the weakness is not the planner but the executor and the snapshot's fidelity on custom widgets. Public docs for the frameworks say little about per-action verification, so adopt it from the Workday bots (chip/pill/value read-back) rather than from them.

### Cited Findings
- Browser-use verification is run-level: after a run, a judge compares the trace and final screenshots to the task and returns `success`/`failure_reason`; no per-action verification is described. — [browser-use README](https://github.com/browser-use/browser-use)
- Stagehand `act()` returns `success`, `message` and the list of actions (selector, method, args); local `cacheDir` replays recorded actions; `observe()` can preview an action before executing. Docs do not describe an accessibility tree or per-action verification. — [Stagehand docs](https://docs.stagehand.dev/v3/basics/act)
- Comparison blogs (vendor-authored, low independence): hand-written Playwright 98%, Browser Use 89.1%, Skyvern 85.85%, Stagehand agent 75% on WebVoyager; Skyvern is described as the strongest on write/form tasks, mainly via vision. — [Skyvern blog](https://www.skyvern.com/blog/browser-use-vs-stagehand-which-is-better/), [noqta.tn](https://noqta.tn/blog/ai-browser-agents-browser-use-stagehand-web-automation-2026)
- Typed human-judgement loop with rules engine for standing answers: Workday driver above. — [B44ken/apply-automation](https://github.com/B44ken/apply-automation)

### Inferences
- Adopt: (a) per-action read-back with the result fed into history (partly done), (b) record-and-replay per tenant (Stagehand-style cache): after one successful dry run of a Workday tenant, store the page-sequence + automation-id -> answer map so next runs are deterministic and the AI only handles new questions, (c) a screenshot to the AI only on repeat-failure (vision fallback, Skyvern-style), not every turn.
- Not worth adopting: swapping to browser-use/Stagehand wholesale; they do not document the Workday-specific handling that matters.

### Gaps
- Could not retrieve the actual browser-use / Skyvern source for element-index and stuck-loop internals; claims above are limited to what docs state.

## Audit: where this project's code likely breaks on a real Workday tenant

### Takeaway
The code already encodes many Workday lessons (formField labels, date spinbuttons, scoped option reading, empty-page waits, ledger). Remaining risks are concentrated in: generic id-agnostic detection (`searchBox`/multiselect), the dropdown reader (`OPTION_SEL` too broad, no chip verification), the stuck detector (fires on the wrong signal), plan validation holes, and the settle() timing model. Items are ranked below. These are inferences from reading code against the findings; none were run.

### Cited Findings
(Code facts, file:line, read this session.)
- snap.py:140-142: Workday date/combo detection keys off `dateSectionMonth-input`, `searchBox`, `data-uxi-widget-type`; the Year/Day spinners are dropped (line 141), so the date field's id is the Month box only.
- snap.py:143: hidden (non-visible) elements are skipped unless `wd`/`wdDate` or radio/checkbox, so a Workday required control rendered as a 1px input is invisible (engine.fix_named_errors at engine.py:431 is a patch for exactly this).
- snap.py:216: buttons include `[data-automation-id*=Button i]`; line 222 filters links by a word list; `primary` is a class/id regex.
- actions.py:10: `OPTION_SEL` is a broad union (`[role=option]`, `[role=listbox] li`, `promptOption`, `menuItem`, many library classes); `visible_options` (231-254) already groups by listbox nearest the control; `close_open_lists` waits for lists to close; `pick_in_scrolling_list` scrolls virtualised lists and matches EXACT text (good).
- actions.py:57-89: `_set_workday_date` types month then year by focusing the spinbuttons and verifies by reading them back (good), only 2 attempts.
- actions.py:92: `set_text` has 3-step fallback with read-back (good) but `_read` falls back to `inner_text`, which can return label text; `_norm` equality accepts a wrong echo.
- engine.py:94-112 `settle()`: domcontentloaded wait (10 s) + 450 ms + 1 s networkidle + `wait_ready` 10 s; then `busy` only logs. engine.py:156: `same` reset while busy < 150 s.
- engine.py:133-185 main loop: key = classify + state_key; `same>=2` -> `ai_step`; `same>=4` -> needs_you; MAX_STEPS 70, MAX_SECONDS 900; `self.clicks` > 3 raises Stuck.
- engine.py:759-896 `ai_page`: one plan per observation; `failed_sets` blocks the Next click; `ai_pages` cap 80; `ask` waits up to 4x; a plan stops at first click.
- plan.py:187-226 `check_plan`: validates known ids, blocks Cancel/Back/etc., refuses MOVE buttons while required fields empty. `required_empty` is computed from the SNAPSHOT before the plan executes and only subtracts fields set in this plan (not fields that actually committed).
- plan.py:180: `FINAL_BTN` is defined but never used; `MOVE_BTN` includes "review" and "submit". Final-submit safety in dry mode relies on engine.py:853 regex, not on plan.check_plan.
- plan.py:94-101: the resume is only given to the AI when the page has textarea/skill-like labels; My Experience pages usually contain "Job Title/Company/Role Description" textarea so OK, but education-only pages get no resume text.
- classify.py: no Workday-specific rules; a Workday "Create Account" page is recognised via 2 password fields; sign-in via 1 password box; "Autofill with Resume / Apply Manually / Use My Last Application" is covered only by `APPLY_WORDS` (apply manually, use my last application).

### Inferences (ranked, concrete fixes)
1. **Scope every Workday control by its `formField-*` block and record the block id in the snapshot.** In snap.py add `f.block = el.closest('[data-automation-id^=formField]')?.getAttribute('data-automation-id')` and `f.wd = el.getAttribute('data-automation-id')`; use `block` as the stable cache key in engine.py:798 (`ck = f.get("name") or f["label"][:200]` -> include `block`). Evidence: PR #101 (repeated `searchBox`). Risk if skipped: phone-code vs "hear about" option mix-ups, wrong cached options reused across fields.
2. **Read-back verification for every combo/multiselect pick, committed to history.** After `apply_answer` for `kind in (combo, select)`, re-read the field's pill/value (`selectedItem`, `promptSelectionLabel`, button text) and mark failure if it does not equal the chosen option; currently `apply_answer` success may be a click without checking. Also verify no stale `selectedItem` from the other field. Add the failed value to `failed_sets` (already blocks Next).
3. **Pre-click validation by committed state, not by plan intent.** In `ai_page`, before any MOVE click, take a fresh `snapshot` (cheap) and re-run `required_empty`/`invalid` on it; abort the click when required fields are still empty or have errors. Today `check_plan` uses the pre-plan snapshot (plan.py:191-221), so a failed set that did not raise still lets Next be pressed, producing the "same page + error" loop.
4. **Fix the no-progress detector.** `state_key` includes field VALUES, so a plan that types text but the page ignores Next looks like progress each turn (values changed) and never trips `same>=4`; and a page whose spinner stays resets `same` for 150 s. Add: (a) per-page attempt counter keyed by (url path + sorted visible required-field labels) capped at ~6 regardless of value changes; (b) "same error text on same field after our fix attempt" counts as a no-progress; (c) distinguish busy-timeout vs content-same in logs and fail a page that is busy > 150 s with a screenshot + `page.reload()` once (Workday spinner hangs are common, per the userscript's reliance on polling).
5. **Treat step-level outcomes as typed codes** (submitted, unavailable/closed, blocked, needs_human(field), error) and write a JSON dump (snapshot minus values, errors, last 5 actions, screenshot path) on any non-submitted exit. This is what the Workday driver does and what makes real-tenant dry runs debuggable. Currently `needs_you` carries a free-text string only.
6. **Dropdown reader hardening (actions.py).** (a) After clicking a Workday prompt, wait for `[data-automation-id=activeListContainer]` (already used at line 247) and read options ONLY inside it; fall back to broad `OPTION_SEL` only when absent. (b) Implement the "prompt icon" fallback (click `[data-automation-id=promptIcon]`/the multiSelectContainer icon when the search box click shows nothing) per PR #101. (c) Skip options inside `selectedItem`/`selectedItemList`. (d) For hierarchical prompts (`promptLeafNode` vs category rows) click category then leaf and verify chip. Existing `_wd_multi` (398-406) is the right place.
7. **Don't drop Workday hidden-but-real controls.** snap.py:143 skips non-visible inputs; extend the `wd` exception to any `data-automation-id` ending in `-input`/containing `formField` descendants with `aria-required=true`, so required controls behind styled wrappers appear in `fields` and in `required_empty`, removing the need for `fix_named_errors` string-matching of "Error-<field>" (engine.py:437).
8. **Repeatable sections: add-block readiness + ordering.** After clicking `panelSetAddButton`/"Add", wait until the NUMBER of `formField` blocks (or `[data-automation-id*=Panel]`) increases before re-observing, and assign entries by block order using the new `block` ids. Current code only relies on `wait_ready` (quiet DOM 0.6 s), which can fire before the new block mounts. The plan prompt's "entry k goes into block k" is correct but depends on the snapshot returning blocks in DOM order (it does) and on date fields carrying their section label (snap.py 159-165 does this).
9. **Date widget:** `_set_workday_date` only retries twice and presses Tab after verifying; add a third fallback that fills `input[role=spinbutton]` elements individually via `press_sequentially` after `click()` (real focus) and accepts the year-only/month-only tenants (some tenants show only Year or `MM/DD/YYYY`). Detect which spinbuttons exist (`dateSectionDay-input` is dropped at snap.py:141 but a DD/MM/YYYY tenant needs it).
10. **Page-transition detection for SPA.** Workday changes the step without URL change; `state_key` uses headings (first 2) which is good. Add the Workday progress bar's current step (`[data-automation-id=progressBarActiveStep]` name from memory/convention, VERIFY on a live page) and "Step N of M" text to the key and to history, so "Save and Continue -> same step" is visible to the AI. Also wait for the OLD page's `data-automation-id=pageHeader`/h2 text to change after a click before declaring `moved`.
11. **Resume parse step.** After uploading on My Information/My Experience the tenant parses and pre-fills blocks, shifting block counts. Wait until `[data-automation-id*=file-upload-item]`/the success indicator and `wait_ready` are done, then re-snapshot BEFORE planning (not part of the same plan). Make the plan add "check parsed entries; fix wrong dates/titles" (source: parser accuracy warning, FastApply article) by always passing the full facts on My Experience/Education pages (`needs_resume` should return True when the page has education/employer labels, plan.py:96-101).
12. **Voluntary disclosures / self-identify:** plan prompt tells the AI to use the facts' diversity answers; ensure `Self Identify` page's date (today) and name fields are handled by rule (answerbank) so the AI is not asked to invent a date.
13. **Cookie banners on tenant:** `dismiss_cookies` (engine.py:83) clicks only a decline-style button; Workday tenants usually show "Accept Cookies" only; the fallback in `do_unknown` (973) never accepts. Accepting essential-only banners that block the Apply button is the practical choice when no reject option exists; add a rule: if a banner covers the form for 2 loops and only "Accept" exists, accept.
14. **Anti-bot:** use the real Chrome channel (already local), persistent profile, human-like delays; on `blocked` do NOT retry the account creation (ledger). No source for Workday-specific fingerprinting; treat as unknown and log the block text + IP type.
15. **Plan-level guard for FINAL submit.** Move the dry-run final-button check into `plan.check_plan` (use the existing but unused `FINAL_BTN`) so a dry run can never click a final button regardless of which code path executes the plan (ai_step `click` at engine.py:918 does not check `self.dry` for final buttons; only ai_page does).

### Gaps
- Not verified against a live Workday tenant this session; ids marked VERIFY (progress bar step, promptIcon, file-upload item) are from convention, not from a cited source.
- The project's `docs/HISTORY.md` and `tests/fixtures/` (only `board_apply_structure_2026-11-18.json` and `linkedin_easy_apply_structure.json` exist) contain no Workday DOM fixture: capturing one is step 1 of the test strategy.

## Test strategy against REAL public Workday tenants in dry-run, and what to log

### Takeaway
Build a fixture-and-replay loop: capture sanitized DOM snapshots from live tenants (never submit), turn each into an offline regression test, and run the dry run with a hard code-level block on the final Submit and typed outcome codes plus a per-step dump. Search for sources found no existing public Workday sandbox; the practical option is real postings on tenants already used (CBA, LSEG, UHG-like), with throwaway-risk limited to account creation.

### Cited Findings
- The Workday driver separates account creation from application and saves credentials only after verified advancement; it ends with exit codes and screenshots on ambiguity. — [B44ken/apply-automation](https://github.com/B44ken/apply-automation)
- Auto-Fill PR #101 added regression tests that encode the bug (hear-about vs phone-code with a shared `searchBox`), the model for fixture-driven tests. — [Auto-Fill PR #101](https://github.com/VK-TECH-LABS/Auto-Fill/pull/101)
- Final submit protection used by another project: `HUMAN_SUBMIT_ONLY` flag asserted in tests. — same PR

### Inferences
- Plan: (1) pick 5-8 public tenants/postings (different companies, include one with the old `formRow` UI); (2) per tenant run dry mode to the Review page; (3) at every page save `snapshot` (field ids, labels, kind, options, errors, block, no typed values) as `tests/fixtures/workday_<tenant>_<page>.json` plus a redacted `page.content()` HTML; (4) write offline tests that load the HTML in Playwright and run snap/classify/plan/actions against it (as the mock-portal tests do, but with real DOM); (5) re-run weekly to detect UI drift.
- Log per step: step no., classify kind, URL path (no query), headings[:2], step name, field count/required/empty/invalid counts, per-action result (set ok/readback mismatch, option list size, popup block id), error texts, `state_key` hash, busy reason and duration, wait_ready result, AI tokens, plan note, outcome code, screenshot path on failure. Never log typed values (repo rule).
- Safety: enforce `dry` in `actions.click` itself (deny when button text matches final-submit regex and dry is on); abort if the page URL contains `/apply/.../review` and a Submit button is visible and dry is on.
- Account side effects: use a dedicated test email alias; budget sign-in attempts via the ledger; skip tenants that require phone/SMS verification.

### Gaps
- No known public Workday sandbox/demo tenant for candidate applications was found.
- Terms-of-use considerations for automated applications on specific employer tenants not researched.
