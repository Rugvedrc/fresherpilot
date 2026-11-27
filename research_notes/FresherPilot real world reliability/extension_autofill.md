# Extension autofill: why it works on test forms but fails on real job sites, and fixes

Scope note: about 8 tool calls of web research (thin on ATS-specific sources; most hits were vendor blogs or generic forum threads) plus a read-only audit of extension/content.js, agent.js, background.js (grep only) and users/54502d27b483/autoapply_log.jsonl (1,124 rows, 2026-10-27 to 11-18). Nothing in the project was modified. The log-derived tallies below come from `scripts.apply_health` and a scratch script in the scratchpad.

## Q1. Web: what breaks autofill in production, and which techniques are reliable

### Takeaway
The best-documented failure is that React/Vue ignore a plain `el.value = x`. The fix is the prototype's native value setter, then a bubbling `input`, `change` and blur sequence. Our `setNativeValue` already does this. The remaining production gaps are untrusted synthetic events (`isTrusted=false`) on custom dropdowns, hidden or re-rendered file inputs, and the absence of any commit verification. I found no ATS-specific documentation for Workday, Greenhouse or Lever failure modes.

### Cited Findings
- Setting `input.value` updates the DOM but not React's state, because React overrides the value setter. The working recipe is focus, native prototype setter (`Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set`), a bubbling `InputEvent('input')` with `inputType` and `data`, a bubbling `change`, `FocusEvent('blur')` and then `el.blur()` so React marks the field touched and validates. `bubbles:true` matters because React delegates events from the root. This is the author's own claim, with no independent test. — [dev.to: How I bypassed React's synthetic event system](https://dev.to/umerheree/how-i-bypassed-reacts-synthetic-event-system-to-automate-form-filling-26fg)
- Other sources agree on the native setter plus a bubbling input event. They disagree on whether a plain `new Event('input')` is enough on React 16 and later (one says it is not). — [Cory Rylan](https://coryrylan.com/blog/trigger-input-updates-with-react-controlled-inputs), [React issue 10135](https://github.com/facebook/react/issues/10135) (search-result list, not individually fetched)
- Events created with `dispatchEvent` have `isTrusted=false`. Some widgets ignore them. Playwright and Cypress avoid this by going through the Chrome DevTools Protocol (CDP). — [dev.to: why faking real browser events doesn't work](https://dev.to/ms_74/why-faking-real-browser-events-doesnt-work-4pp1), [Dynatrace community](https://community.dynatrace.com/t5/Troubleshooting/How-to-interact-with-trusted-events-in-a-Browser-Clickpath/ta-p/222074)
- File upload by extensions follows one pattern: build a `File` from bytes, add it to a `DataTransfer`, set `input.files = dt.files`, then dispatch a bubbling `change` (and `input`). A testing-library issue reports React `onChange` not firing for uploads in some setups. — [gist: devAgam upload via extension](https://gist.github.com/devAgam/d88bb2acb613cf5f3af9b116e4f93c46), [testing-library/user-event#380](https://github.com/testing-library/user-event/issues/380)
- Workday selectors should use `data-automation-id`, `data-uxi-element-id` and `data-uxi-widget-type`, and should ignore dynamic ids starting with `wd-`. — [Nexthink docs: element selectors for Workday](https://docs.nexthink.com/platform/user-guide/adopt/guide-creation-and-management-from-nexthink-applications/configuring-adoption-settings/use-case-element-selectors-for-workday)
- Dropdowns whose options load only after a previous choice, or that change dynamically, defeat naive "select item" and keystroke automation. These are UiPath and Appian forum threads, not Workday-specific. — [UiPath forum](https://forum.uipath.com/t/website-selectors-not-responding-appropriately-to-uipath-activities/403535), [Appian community](https://community.appian.com/discussions/f/new-to-appian/35133/appian-application-using-selenium-java---facing-issue-with-drop-down-value-selection-and-date-selector-picker)
- Simplify's own help centre says coverage varies by company-specific ATS and offers "autofill not supported" and "incorrect autofill" reports. Third-party guides say custom-component questions are where autofill tools fall back to guessing. These are vendor or third-party claims. — [Simplify help](https://help.simplify.jobs/articles/8717287-autofill-not-supported), [jobwizard.ai](https://jobwizard.ai/blog/why-do-autofill-tools-miss-custom-questions)

### Inferences
- Our `setNativeValue` (content.js:331) already follows the documented recipe. The remaining text-input gap is that it uses plain `Event('input')` rather than `InputEvent`, and the blur is a plain `Event`, not a `FocusEvent`. It also never calls `el.blur()` (it relies on `closeDropdown` in some paths). This is cheap to align with the recipe.
- Test forms are probably native, mounted once, and have no validation or async options. Real sites add all of these, which would explain why the same dispatch code passes on the harness and fails live. The web sources do not prove this. It comes from the code audit below.
- Open-source and commercial tools (Simplify, Jobright, Teal, LazyApply) have no public documentation of their techniques. I found nothing on their internals, so I cannot say how they handle each case.

### Gaps
- No primary source found on how Simplify, Jobright, Teal, LazyApply or Browserflow implement dropdown, date-picker or iframe handling.
- No source found on Greenhouse, Lever, Ashby, SmartRecruiters or Workday DOM quirks for extensions. The `react-select` plus `chrome.debugger` trusted-event question returned nothing specific.
- Nothing verified on async validation timing or on date-picker masking beyond one UiPath anecdote.

## Q2. Audit: failure codes by site, our bugs versus unavoidable

### Takeaway
Most failures are not form-fill bugs. The largest block is closed postings (211) and LinkedIn limits. The real fill-side gaps are the review and submit button not being found (Indeed), mandatory-question rejections (Naukri), and the validation loop (LinkedIn).

### Cited Findings (from the project's own logs, so no URL; file `users/54502d27b483/autoapply_log.jsonl`)
- Totals: applied 213, skipped 461, parked 53, failed 31, waiting 64. Failure codes from `apply_health`: closed_posting 211, other 87, needs_human 41, user_skipped 39, limit_reached 28, button_not_found 27, auth_required 25, page_error 23, validation_loop 16, too_many_steps 15, stuck_timeout 13, wrong_page 8, already_applied 7, captcha 5.
- Applied by site: LinkedIn 99, Naukri 42, Wellfound 40, Indeed 20, Internshala 6, Telegram-sourced 4.
- LinkedIn: skipped/closed_posting 195 and limit_reached 27 (unavoidable job state); validation_loop 15 (our bug); needs_human 11; waiting/auth_required 19, which is Workday "Create Account" repeated about 20 times on 11-18 for LSEG (needs an account-creation flow).
- Indeed: skipped/button_not_found 9. Many "run stopped while it waited" entries say "The review page does not expose a visible submit button". The AI's clickable list did not include the Submit button (our bug in `agent.snapshot`). Cloudflare/reCAPTCHA waiting/parked 5 and sign-in required 13 (largely unavoidable; per CLAUDE.md the owner must solve these).
- Naukri: button_not_found 10, wrong_page 4. Two entries say "application was rejected because mandatory questions were not answered", i.e. a required recruiter question was left empty (our bug).
- Internshala: failed/page_error 8, a spike worth checking (possibly the "similar jobs" modal or tab handling).
- Wellfound: the best flow, 40 applied against 5 parked or skipped.
- Infrastructure errors: "No current window", "No tab with id", "Page.wait_for_timeout: Target page ... has been closed" (4 on Telegram-sourced company-site runs) and "no result within 12 minutes (killed)" (4 times on 11-18). All are our tab and process handling.
- The 87 "other" are mostly job-state strings (already submitted, no Apply button, not eligible for location, removed) that `failures.classify` does not recognise, so the ranking overstates "unknown".

### Inferences
- Unavoidable: closed postings, LinkedIn daily limit, Cloudflare/reCAPTCHA, location-ineligible jobs. Roughly 55-60% of non-applied outcomes.
- Our bugs, by volume: LinkedIn validation_loop, Indeed and Naukri "button not found" (the submit or review button missing from the hint list), the Workday account wall, tab or window lifecycle errors, and the 12-minute kills.

### Gaps
- Events are not tagged with a stable failure code per site. The attribution above relies on regex classification of free-text AI details, and 'none' (no uid) rows hide about 80 events.

## Q3. Missing retry, verification and self-check loop

### Takeaway
`apply()` in content.js reports success when the code ran, not when the page accepted the value. There is no read-back, no validation-error scan, no re-collect for conditional fields, and no retry with a different technique. That is the main reason a fill that passes on a clean test form fails on a real one.

### Cited Findings (code audit, all in `extension/content.js` unless noted)
- `apply()` (line 435) returns `true` for text inputs (`setNativeValue`, line 477), for checkboxes (line 474, `return true` even if the click did nothing) and for `el.click()` on radios, with no check that the value committed. Only the combobox path returns a truthful result.
- `__jobFinderFill` (line 595) runs one pass: it collects fields once, asks the AI once, applies once, and shows a toast. Fields that appear after a choice (conditional or cascading questions) are never collected. `collect()` is called a second time only while waiting for the first fields.
- Once an answer is applied, the summary counts `filled` from `ok`, so "filled 12" can be wrong.
- `attachResume` (line 416) assigns `files` and dispatches events, then `summary.files++` with no check that the site showed the file (name chip, parse spinner) or that the input was not replaced by a re-render.
- `chooseComboOption` (388) uses synthetic `MouseEvent`s (`isTrusted=false`), tries 2 attempts, and a fixed 8x150 ms wait. React-select and Workday listboxes often need keyboard events or real input (see Q1 on `isTrusted`).
- Date inputs: `setNativeValue` is used for `type=date`, `month`, `number`. Masked or widget date pickers (Workday-style, with Month/Year segments) are not handled except through `type` detection.
- `__jfForceFill` (502) does have a retry mechanism (it rotates candidate values on validation messages) but it only runs inside LinkedIn Easy Apply dialogs, and the values it invents (`NA`, `1`, `Yes`) are guesses, not read-back checks.
- Cross-origin iframes are covered only by `allFrames:true` injection (background.js:85). Closed shadow roots are not reachable (`roots()` at line 31 walks open roots only).
- `agent.js` `snapshot()` (104) lists only `a, button, [role=button]...` capped at 160, with the dialog first and `.slice(0, 40)` for the rest of the page. Submit buttons that are `div`/`span` with an onClick, or past the cap, are invisible to the AI, which matches the Indeed "review page does not expose a submit button" log entries.
- `agent.js emptyRequired()` (160) checks `input/select/textarea` values only. It misses custom comboboxes, contenteditable boxes and ARIA radios.

### Inferences
- A verify-and-retry loop inside `apply()` is the highest-leverage change: after each field, read the committed state (`el.value`, `checked`, shown text of a combobox, `aria-invalid`, nearby error text) and retry once with a second technique before reporting.

### Gaps
- I did not run the extension live in this audit (read-only constraint), so which of these gaps fires most on each real site is inferred from the log text, not measured.

## Q4. Prioritized fixes (file, function, change)

### Takeaway
Do the verification loop and the Submit-button visibility first. They address the two biggest fill-side groups (validation_loop plus the many "no submit button" entries) with the smallest changes.

### Cited Findings (recommendations; no external source unless linked)
1. `extension/content.js`, `apply()` and `__jobFinderFill`: add `verify(entry, value)` after each apply. Check `el.value` equals the value for text, `checked` for radio and checkbox, shown text for combobox, and absence of `aria-invalid="true"` or an error sibling. On failure retry once with the alternate technique (see 2 to 4), then mark `needs_review`. Count `filled` only on verified success.
2. `content.js`, `setNativeValue`: use the documented recipe: `focus()`, native setter, `InputEvent('input', {bubbles:true, inputType:'insertText', data})`, `change`, `FocusEvent('blur')`, `el.blur()`. Add a keyboard fallback for masked inputs. Source: [dev.to](https://dev.to/umerheree/how-i-bypassed-reacts-synthetic-event-system-to-automate-form-filling-26fg).
3. `content.js`, `chooseComboOption` and `openDropdown`: add a keyboard path (type text, ArrowDown, Enter), wait on a MutationObserver for the listbox instead of fixed sleeps, and re-read the displayed value to confirm. For widgets that ignore untrusted events, ask `background.js` to use `chrome.debugger` (`Input.dispatchMouseEvent`/`dispatchKeyEvent`) for a trusted click. That requires adding the `debugger` permission, which shows a Chrome warning bar, so reserve it for the retry path. Source on `isTrusted`: [dev.to](https://dev.to/ms_74/why-faking-real-browser-events-doesnt-work-4pp1).
4. `content.js`, `__jobFinderFill`: loop collect, fill, wait 600 ms, collect again, up to 3 rounds, so conditional and cascading questions are filled. Stop when no new fields appear.
5. `content.js`, `attachResume`: after setting files, wait for the page to show the file name or for `input.files.length` to stay at 1 after 1.5 s. Retry with a drop event on the dropzone if it does not. Source for the pattern: [devAgam gist](https://gist.github.com/devAgam/d88bb2acb613cf5f3af9b116e4f93c46).
6. `extension/agent.js`, `snapshot()`: remove the 160 and 40 caps for the dialog, and include `div/span` elements with `cursor:pointer` or an `onclick`, plus any element whose text matches Submit, Review, Next, Continue, Apply. Then Indeed's review step stops looking "buttonless". Also extend `emptyRequired()` to comboboxes, contenteditable and ARIA radios.
7. `agent.js` or `background.js`: on a validation error, read `[aria-invalid=true]` and `[role=alert]` text, send it to the AI step, and re-run `__jobFinderFill(true)` once on only those fields. Today the loop repeats "same step" and ends as validation_loop.
8. `fresherpilot/apply/failures.py`, `classify` rules: add patterns for "already been submitted / already applied", "no Apply button", "not eligible", "job posting removed / not found / 404" so the 87 "other" rows land in job-state codes (no retry) and the ranking is honest. Add per-site code to each log row.
9. `background.js`: fix tab lifecycle ("No tab with id", "No current window", "Target page closed") by re-resolving the tab id before each message, and treat the 12-minute kill as a stuck code with a screenshot of the state.
10. `fresherpilot/apply/autoapply.py` and the Naukri playbook: before clicking the final Apply, find required recruiter questions (the "mandatory questions" rejection) and either fill or park the job. Workday "Create Account" should route to the site-apply pipeline (`site_apply.py`) instead of being polled about 20 times.

### Inferences
- Items 1, 4, 6 and 7 together are the missing "self-check loop". They need no new permissions.
- Item 3's trusted-input path is the only change that adds a permission or user-visible warning, so decide that with the owner.

### Gaps
- I did not test any of the recommendations, and no source validated that `chrome.debugger` trusted input fixes specific ATS widgets here.

## Q5. User-facing flow: status, fewer stalls, human only when needed

### Takeaway
The pipeline already has a status panel, commands and "needs you" parking. The main user-visible pain is repeated waiting loops (Workday create-account 20 times, Cloudflare 5 times) and runs ending without a clear reason.

### Cited Findings (from the logs and code)
- "waiting" events repeat the same message every 30 s (Workday account wall on 11-18 17:18-17:25, Cloudflare on Indeed on 10-27), so the owner sees a flood instead of one prompt.
- Cloud and Telegram-sourced runs produced four "Page.wait_for_timeout: Target page ... closed" errors and four 12-minute kills in one morning.
- Per CLAUDE.md, a run nobody picks up ends after 150 s and a silent extension ends after 10 min. Failed attempts are tripped per source after 3 of 5 break (`failures.tripped_sources`).

### Inferences
- Send ONE human-needed message per job (what is needed, the tab is open) and then wait silently with a countdown; auto-skip after N minutes.
- Show a per-field result in the panel (filled and verified, needs you, failed) so the owner reviews only orange fields. This follows directly from fix 1.
- Park a job as "needs account" once per portal host and let `site_apply.py` handle it, instead of polling.
- Fail fast on closed postings: `preflight_closed` already exists for LinkedIn. Extend it to Indeed and Naukri, since closed postings are the largest single block of skips.

### Gaps
- No usage data on how long the owner waits per stall, so the time saved by these changes is unknown.
