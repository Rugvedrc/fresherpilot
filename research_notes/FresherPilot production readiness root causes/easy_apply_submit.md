# Easy Apply pipeline: root causes of failed and falsely "applied" submissions (LinkedIn, Indeed, Naukri, Internshala, Wellfound), Nov 2026

Method: a read-only audit of `extension/background.js`, `extension/agent.js`, `extension/content.js`, `fresherpilot/apply/autoapply.py` and `fresherpilot/apply/route.py`. I replayed the owner's logs with scratch scripts: `users/54502d27b483/autoapply_log.jsonl` (2,464 rows, Oct 27 to Nov 24 2026) and `autoapply_steps.jsonl` (4,732 per-step decisions, Nov 5 to Nov 24, logging URL, action and reason but not page text). I ran `python -m scripts.apply_health` (read-only). Web and GitHub research covered open-source Naukri, LinkedIn and Indeed bots. No project file was changed, no job was applied to, and the app was not restarted. The earlier notes already cover React value setters, snapshot caps, "button not found" on Indeed, and closed postings ("Easy apply automation pipelines/naukri_indeed.md" and "FresherPilot real world reliability/extension_autofill.md"). These notes concentrate on how the system decides "applied", the Naukri question flow, and the classes of cause behind both.

Code citations use `file:line` in this project as the source. Line numbers are from the working tree on 2026-11-24.

## 1. Where "applied" is decided, and what evidence each path needs

### Takeaway
Nothing verifies "applied". The extension reports `applied` and the server records it (`report()` → `applicant.set_application(uid,"applied")` → visited and Telegram sync, and the job leaves `eligible_jobs` for good). The extension reports it whenever the step decider returns `done`, or `skip` with "already applied". Seven paths produce that answer. Only some of them need a confirmation signal from the board. The largest unguarded path is that the AI navigator may answer `done` on any page. The server returns that answer unchecked, with no `submitted` requirement and no board-specific signal. The logs show it marked at least 11 Naukri "Apply on company site" redirects as applied, plus roughly 19 Naukri pages judged only from their title "Apply Confirmation", and one Indeed "Preparing review" page.

### Cited Findings
- **Final sink, no evidence field.** `report(event, uid, detail)` accepts any `applied` from the extension and, for `applied`/`emailed`, calls `applicant.set_application(uid, "applied", note="auto-applied")` and `visited.mark(...)`. No proof is passed or stored. Only the free-text `detail` (for example "Naukri") is kept. — `fresherpilot/apply/autoapply.py:670-738` (sink at 727-735)
- **Applied jobs never come back.** `eligible_jobs` drops uids whose application status is "applied" (`applied_uids`), so a false "applied" permanently loses the job. — `fresherpilot/apply/autoapply.py:224-226`
- **Extension side: two ways to get "applied".** `decision.action === "done"` returns `{event:"applied"}` at once. `decision.action === "skip"` whose reason starts with "already applied to this job earlier" also returns applied. — `extension/background.js:432-439`
- **Path A, the AI says `done`.** `NAV_PROMPT` defines done as "the page clearly confirms the application was submitted". `_decide` returns the AI decision with no check: `submitted` is not required, `CONFIRMED` is not re-checked, and there is no per-board signal. Only `click` answers are validated (key exists, not in NEVER_CLICK). — `fresherpilot/apply/autoapply.py:959-981, 1309-1339`
- **Path B, `CONFIRMED` regex after our own submit.** It checks `submitted and CONFIRMED.search(full)`, where `full` is up to 8,000 characters of the whole page (`full_text`), not the dialog. — `autoapply.py:983-987, 1215-1216`; `agent.js:149`
- **Path C, playbook `_SENT` regex** after submit, run on dialog text plus the first 3,000 characters of the page. — `autoapply.py:1027-1029, 1040-1041`
- **Path D, success decided by absence.** (a) Wellfound: "Send application clicked and the form is gone" counts as done. (b) Internshala: any snapshot after `submitted` is `done` ("application submitted once"), with no page evidence at all. (c) The extension retries up to 3 times when the chosen button vanished after a submit, hoping a later look confirms. — `autoapply.py:1047-1048, 1250-1251`; `background.js:507-515`
- **Path E, an "Applied" button or text before any submit counts as applied.** The check runs whenever `not submitted and not filled` (`ALREADY_BTN`, `ALREADY_TEXT`, or `snap.already`). The extension resets `filled = false` after every click, and `submitted` only becomes true for labels matching `submit|send application|finish`. So this "before we touched it" check also runs in the middle of a flow after our own Naukri "Apply" click. Naukri's Apply and Save never set `submitted`. — `autoapply.py:1260-1264, 1326`; `background.js:516, 525`; `agent.js:141-146`
- **Path F, Forms.** `applyWithForms` turns a SKIPPED board application into "applied" when an attached Google Form was submitted (`formOk && main.event === "skipped" ? "applied"`). — `extension/background.js:337-358`
- **Path G, set-aside review jobs.** A "review" job resumed by Continue is reported "applied" ("form filled; submitted by you") with no page check. — `background.js:585-586`
- **The logs, last step before each `applied` event:**
  - LinkedIn: 158 were "confirmation shown after submit" (path B) and 22 "already applied" (path E).
  - Indeed: 76 were path B, 18 path E, and 1 was the AI answering "done" because "The page shows '100% Preparing review'" (Nov 19, Khoj IT). That was a false applied: Submit was never pressed.
  - Naukri: 28 "already applied" (path E), and about 35 AI `done` answers (path A) with reasons such as "The page title indicates Apply Confirmation and no form fields are present".
  - Internshala: 8 were the path D "submitted once" rule. Wellfound: 4 were "send gone".
  — scratch analysis of `users/54502d27b483/autoapply_log.jsonl` + `autoapply_steps.jsonl`
- **11 Naukri "applied" events ended on `naukri.com/myapply/showAcp?...`.** That is Naukri's "Apply Confirmation" interstitial after "Apply on company site" ("You were redirected to the company website to complete..."). The AI said done there, for example: Qualcomm x2, HDFC Bank, Turing, Vyntics, Knowledgesprint, Growbiz, Saiha, Telefonica Tech, SmartDocs. The same jobs had been judged `skip`/`needs_user` by the AI on an earlier run ("the actual application is on the company site"), so the verdict is nondeterministic. — scratch analysis of the step log (e.g. Vyntics 17:33 `skip` → 05:08 `done`)
- **Why the showAcp pages were not handed to the site runner.** `handoff_to_site` → `route.reclassify_after_landing` returns None when the landed host is a board host, and showAcp is on naukri.com. So the job stays in the Easy Apply loop and the AI judges the interstitial. — `fresherpilot/apply/route.py:211-218`; `autoapply.py:447-461, 1205-1212`
- Open-source comparison: GodsScion's LinkedIn bot also records success as soon as the Submit click succeeds. The later "Done" click is only cleanup, and there is no "Application sent" check. — [GodsScion runAiBot.py](https://raw.githubusercontent.com/GodsScion/Auto_job_applier_linkedIn/main/runAiBot.py)

### Inferences
- Root cause class 1 is **success decided by "an action ran", or by an AI reading a page, rather than by a board-specific positive signal tied to this job and this attempt.** Paths A, D, F and G need no confirmation at all. Path B confirms on whole-page text. Path E treats any "Applied" marker as proof without asking whether this attempt failed a moment ago.
- Root cause class 2 is **phase state reconstructed from booleans and free-text history.** `submitted` and `filled` are two booleans that the label regexes set and every click resets. "Have we already pressed Apply on this job in this run (or an earlier one)?" is not stored. So the guard meant for "before we started" (path E) also fires after a failed attempt.

### Gaps
- `autoapply_steps.jsonl` keeps no page text, so I cannot prove which of the ~19 title-only Naukri `done` events on `saveApply` were "Applied to ..." pages and which were "Oops! ... incomplete information" pages. Both live on `/myapply/saveApply`, and a GitHub bot author says navigation there alone is not success (see section 2).
- I did not verify whether Naukri shows an "Applied" marker on the job page after an "incomplete information" rejection. The logs suggest it (section 2), but I saw no live DOM.

## 2. Naukri recruiter questions: why it "clicks Apply again" and then calls it applied

### Takeaway
Naukri's questions are a chatbot drawer (`.chatbot_Drawer` / `[id*=ChatbotContainer]`). Bot messages sit in `.chatbot_ListItem.botItem .msg`, the answer goes in a contenteditable `div.textArea` or in radio labels (`.ssrc__label`), and it is sent with `div.sendMsg`, whose text is "Save". The answer to the last question IS the submission. Our decider breaks this in three linked ways:
1. A global rule forbids clicking any button labelled "Save" (meant for "Save job").
2. The AI is offered the page's own "Apply" button that sits behind the open drawer.
3. The AI is told "the form is ALREADY FILLED and all required fields have values" just because the filler ran.

So the AI presses the page "Apply". Naukri then posts the application without the answers and shows "Oops! Your application was not accepted due to incomplete information". A later run sees an "Applied" marker or the "Apply Confirmation" title and records APPLIED.

### Cited Findings
- **Drawer DOM, from a maintained Selenium bot.**
  - `_DRAWER = "[id*='ChatbotContainer'], .chatbot_Drawer"`
  - `_BOT_MESSAGES = ".chatbot_ListItem.botItem .msg, .chatbot_ListItem .botMsg .msg"`
  - `_USER_MESSAGES = ".chatbot_ListItem.userItem .msg, .userMsg .msg"`
  - radios: `.singleselect-radiobutton-container`, `.ssrc__radio`, `.ssrc__label`
  - send: `.sendMsg, .sendMsgbtn_container .sendMsg`
  - text: `.chatbot_SendMessageContainer .textArea[contenteditable='true']`
  - checkboxes: `.multiselectcheckboxes`, `.mcc__label`

  — [GuptaSoujanya/Morrow naukri_bot/chatbot.py](https://github.com/GuptaSoujanya/Morrow/blob/main/naukri_bot/chatbot.py) (fetched via `gh api`)
- That bot's chatbot loop does the following:
  1. Waits for the question text to paint before reading it ("The drawer becomes visible before Naukri renders the question").
  2. Types into the contenteditable and returns true "only after DOM verification" (it re-reads the text and retries with `execCommand('insertText')`).
  3. Checks `radio.is_selected()` after a label click.
  4. Waits up to 6 s for the send control to stop being disabled. Its comment: an answer inserted in one step "was left unsent and the application never confirmed: four of four such jobs failed".
  5. Detects progress by comparing a tuple of (bot messages, user messages, radios, checkboxes, inputs, latest question).
  6. Abandons on an unanswerable question rather than guessing.
  7. Ends successfully only on "drawer_closed" or a sign-off message.

  — [Morrow chatbot.py](https://github.com/GuptaSoujanya/Morrow/blob/main/naukri_bot/chatbot.py)
- The same project's `apply_to_job` "report[s] only verified outcomes":
  - It hooks `fetch`/XHR for `apply-workflow|/v1/apply` and reads the HTTP status and `validationErrors[].message`. Quota code 403009 means "Daily quota of jobs exceeded".
  - After the chatbot it requires `verify_applied()`: visible "successfully applied" / "application sent" text in an element's own text, or an applied marker (`.already-applied`, `[id='apply-button'][disabled]`, exact text "applied").
  - Otherwise it reloads the job page and looks for `span#already-applied` ("Naukri never flips the apply container in place").
  - Anything else becomes `ERROR "application outcome was not verified"`.
  - It also notes that Naukri debits the day's quota "when it accepted the click, before any questionnaire opens", and that an unfinished questionnaire "does not give it back".

  — [Morrow naukri_bot/apply.py](https://github.com/GuptaSoujanya/Morrow/blob/main/naukri_bot/apply.py)
- Another Naukri bot, documented as verified 2026-09-28:
  - The job page renders TWO "Apply" buttons (desktop plus a hidden mobile one that "silently no-ops").
  - Questions come in `.chatbot_Drawer` ("answer each question (label options) then click .sendMsg").
  - "Submission is confirmed by the saveApply page showing: Applied to "<role>". A saveApply navigation alone is NOT success - it can render 'Your application was not accepted due to incomplete information'".
  - Its state probe has `applied: /Applied to/i`, `rejected: /was not accepted/i` and `drawer`, and the outcomes are SUBMITTED / REJECTED / NEEDS_HUMAN / FAILED.

  — [Abhishek-Gharat/jobsearch apply_naukri_v2.py](https://github.com/Abhishek-Gharat/jobsearch/blob/main/apply_naukri_v2.py)
- **Our snapshot does see the drawer.**
  - `currentDialog()` falls back to `[class*=Drawer]`, and the clickable selector includes `label.ssrc__label, div.sendMsg`. So the drawer is "the dialog", its radio labels are items, and "Save" is a `div`. — `extension/agent.js:92-102, 107`
  - The step log shows it: `dlg: [['aa','Save','div']]`, and for radio questions `[... 'label' ..., ['af','Save','div']]`. — `autoapply_steps.jsonl`
- **The "Save" ban.**
  - `NEVER_CLICK` starts with `^\s*save\s*(job)?\s*$`, which matches the drawer's "Save" exactly. `NAV_PROMPT` also says "Never click: Save (job)". — `autoapply.py:979, 988-989`
  - When the AI picks the drawer Save, `_decide` refuses it ("leaves or derails the application; it is not allowed") and asks for "a different element". The step log records the AI's next answer: "The 'Save' button (af) was rejected as a navigation element...", and later "The 'Save' button (aa) is for bookmarking the job, not submitting the application. The 'Apply' button (aj) is ...". — `autoapply.py:1323-1331`; step log (Graduate Associate, Nov 23 12:38; Natcare Walk-in, Nov 23 12:40 and 13:33)
- **The layers contradict each other on "Save".** The repeated-click rule treats `^(save|done|update|apply)$` inside a dialog as a forward button ("moving on with 'Save'"). The Naukri playbook clicks Save. NEVER_CLICK and the prompt forbid it. — `autoapply.py:1233-1241` vs `988-989`, `1100-1114`
- **Background buttons are offered while a modal is open.** With a dialog open, `_decide` sends the dialog items plus `outside[:8]` page buttons. The snapshot pool adds up to 90 non-dialog elements. The page's "Apply" (key `aj`/`aq`) was therefore a legal choice while the drawer was open. — `autoapply.py:1286-1289`; `agent.js:117`
- **A false "filled" claim is given to the AI.** After `__jobFinderFill`, the extension sets `filled = true` unconditionally (`background.js:470`). `_decide` then tells the AI: "FILLER STATUS: the form on this step is ALREADY FILLED and all required fields have values. Do NOT answer 'fill'; press Next / Continue / Review / Submit". The AI's reasons repeat it ("The form is already filled. Clicking 'Apply' is the correct action to submit the application"). — `autoapply.py:1302-1304`; step log (Natcare, Nov 23 17:08)
- **Fill success is not verified for chat inputs.** `setAndVerify` returns `true` for contenteditable elements without reading anything back. Radio `apply()` returns `any = true` after `el.click()` without checking `isChecked`. `emptyRequired()` checks only `input/select/textarea` with `required`/`aria-required`, so a contenteditable chat box is never "missing". — `extension/content.js:373-377, 505-515`; `extension/agent.js:164-182`
- **No read-back of the chat transcript.** Nothing in our code reads `.userItem` bubbles, the latest `.botItem` question, or the send button's disabled state. Progress is inferred from history strings such as "Naukri Save" in the last 3 entries. — `autoapply.py:1050, 1102, 1111, 1117-1119` (string-matching `history`)
- **Logs: the incomplete loop.**
  - 9 Naukri jobs hit "not accepted due to incomplete information" at least once. Their final outcomes: 4 applied (2 "already applied earlier", 2 "applied by you"), 3 skipped, 1 failed, 1 parked.
  - One example: "Hiring Fresher SDET (Info Edge)", Nov 24. At 03:46 it was rejected as incomplete. At 03:49 the playbook ran Save, Save, then the AI pressed page "Apply (aj)". At 03:58 the next run's first look returned "already applied to this job earlier" and the job was recorded as APPLIED.
  - Natcare Walk-in and Graduate Associate (Cross-Functional) were retried 7 or more times across runs and each time ended at the same rejection.

  — scratch analysis of the step log
- **The Nov 24 playbook rules still end in rejection.** At 04:43-04:44 the sequence was: fill, Save (radio Q1), fill, Save (text Q2), fill, Save (radio Q3 with options incl. "Skip this question"), wait, then the page went to `saveApply` with "rejected due to incomplete mandatory questions". So answers were sent but at least one was not accepted (unverified commit, or an answer Naukri rejected). No read-back exists to tell which. — step log (Graduate Associate, Nov 24 04:43-04:44); content.js `naukriQuestion` 114-125, 150-character cap 285-286, Skip filter 226-227
- Naukri recruiters attach questionnaires and custom questions that interrupt apply. — [Naukri recruiter FAQ](https://recruiterfaq.naukri.com/2016/09/16/job-posting-questionnaires), [Naukri custom questions](https://recruiterzone.naukri.com/custom-questions-with-job-posting) (cited in the earlier notes)

### Inferences
- The owner's symptom ("writes the answers then clicks Apply again") comes from four structural causes acting together:
  1. Button semantics come from a global, context-free label blacklist and allowlist, so "Save" means "bookmark" everywhere.
  2. Modal scope is not enforced: background buttons stay clickable while a drawer or dialog is open.
  3. Fill status is asserted, not observed ("ALREADY FILLED").
  4. The board flow is modelled as a regex playbook keyed on history substrings, not as a state machine with expected transitions. "Save sent → a new bot message or user bubble must appear" is never checked.

  A per-board fix for "Save" alone would leave the other three in place.
- The false "applied" after a rejection is cause class 2. "Already applied" is trusted without knowing this system's own prior attempt was rejected. Path E should be disabled for any job with a recorded failed or incomplete attempt, or require a stronger marker (reload plus `#already-applied` plus no "was not accepted" text).
- "Apply on company site" on Naukri is also a routing cause. The job was queued as Easy Apply (board default) and the external button was only discovered at run time. Morrow classifies the button before clicking and skips external ones as `EXTERNAL_SKIPPED`.

### Gaps
- Exact current markup of the Naukri text-answer container and the send button's disabled class. Morrow's selectors are from 2026, but I did not see Naukri's DOM live (read-only).
- Whether the hidden duplicate mobile "Apply" button affects our `_APPLY_BUTTON` "exactly one hit" rule (`autoapply.py:1069-1074`). `rendered()` filters invisible elements, so probably not, but this is not verified.
- Naukri's apply API response for an incomplete questionnaire (status and message). Morrow parses `validationErrors[].message` but does not document the incomplete case.

## 3. Indeed: what fails, our bugs versus Cloudflare

### Takeaway
Indeed works for most submits: 77 applied by the extension, 76 of them through `CONFIRMED` after pressing "Submit your application". About 53 of those were decided while the URL was still `smartapply.indeed.com/.../form/review-module`, so the proof is page text matched during the transition, not the post-apply page. Failures are a mix:
- Unavoidable: reCAPTCHA or Cloudflare, about 20 parked rows; closed or "can't find this page" postings, about 14.
- Ours: the review page judged "no visible submit button" (about 13); tab and window lifecycle errors ("tab closed" 12, "No current window" 5); "the chosen button disappeared" (5); no-progress loops (7); and one false applied at "Preparing review".

### Cited Findings
- Indeed outcomes from the log:
  - applied: 77 "Indeed", 19 "already applied earlier", 7 by the owner
  - skipped: "tab closed" 12, "review module page does not display a visible submit button" 9 (plus about 4 similar wordings), "no longer accepting" 7, "no progress: same step repeated" 7, "chosen button disappeared" 5, "can't find this page / Not Found" 7, "too many steps" 3
  - parked: reCAPTCHA about 19
  - failed: "No current window" 5

  — scratch analysis of `autoapply_log.jsonl`
- The step before an Indeed `done`: 75 of 77 were "playbook: Indeed Submit your application" on `form/review-module`. The `done` then came on `review-module` in 53 cases and on `form/post-apply` in 24. — step log
- The Indeed playbook picks the furthest forward button by label rank (Submit > Review > Next/Continue) and requires exactly one match. A step with no label match falls to the AI. — `autoapply.py:1022-1026, 1077-1086`
- `STEP_WORD` was widened to catch div/span "Submit your application" (comment: 7 runs ended "no visible submit button"). `BUSY_TEXT` includes "preparing (your |the )?review". Yet the AI still answered `done` on "100% Preparing review" (Nov 19), because the AI path is unguarded (section 1, path A). — `agent.js:34, 109`; step log
- Indeed's own help: "After you submit your application, you'll get an on-screen confirmation". A confirmation email comes separately, and the application appears in My jobs → Applied. "Some employers include extra steps after you apply". Employer skill questions "must [be answered] before you can continue". — [Indeed Help: Applying for a job on Indeed](https://www.indeed.com/help/job-seekers/articles/204652920-applying-for-a-job-on-indeed?hl=en&co=US)
- Indeed Apply posts the application to the employer's endpoint, which must return 2XX. Indeed's docs say applicants "review their application details, then click Submit your application". — [Indeed Apply docs (search summary)](https://docs.indeed.com/indeed-apply/apply-with-indeed)
- Earlier notes: Indeed shows CAPTCHAs aggressively even to stealth browsers, and Cloudflare blocks automated viewjob loads. — [beatwad/LinkedIn-AI-Job-Applier-Ultimate](https://github.com/beatwad/LinkedIn-AI-Job-Applier-Ultimate) (via the earlier notes); CLAUDE.md Nov 18

### Inferences
- The Indeed "sometimes fails" symptom is mostly the generic classes: tab lifecycle, buttons not identified on a re-rendered review page, and an unguarded AI. Cloudflare and reCAPTCHA cover about 20 of about 75 non-applied rows.
- For success, the strong Indeed signal is the URL `.../form/post-apply` plus the on-screen confirmation. A Submit-then-`CONFIRMED` match while the URL is still review-module should wait for post-apply, up to N seconds, before declaring done. Some of the 53 review-module confirmations may be real, since the SPA can repaint before changing the URL, but they are not proven.

### Gaps
- The review-module page text was not captured. I cannot rule out that `CONFIRMED` matched boilerplate on the review page itself. Re-capture one live review page (dry) to settle it.
- "Some employers include extra steps after you apply": what these look like on smartapply, and whether our `done` fires before them.

## 4. How other auto-apply tools structure the step loop, button choice and success check, and what users report

### Takeaway
Most open-source bots are weaker than ours on verification: they count the Submit click as success. The better ones share three habits: they scope button search to the open modal; they classify the apply button before clicking (native versus external); and they require a positive, board-specific "applied" signal, with a reload check as a fallback and typed outcomes such as SUBMITTED / REJECTED / NEEDS_HUMAN / ERROR. Commercial tools are opaque. Vendor and competitor posts admit that "applied" is often reported when the submit never went through.

### Cited Findings
- **GodsScion (LinkedIn)**:
  - The step loop clicks the Review button if present, else Next, by aria-label or text.
  - Success = `wait_xp_click(modal, submit_button_xpath, 2)`, then `date_applied = now()`.
  - Stuck detection: `questions_are_stalled` (same unanswered set twice) raises `UnansweredQuestions`, and `next_counter >= 15` means "stuck".
  - It leaves unknown answers empty "instead of guessing".

  — [runAiBot.py](https://raw.githubusercontent.com/GodsScion/Auto_job_applier_linkedIn/main/runAiBot.py)
- **beatwad / AIHawk lineage (LinkedIn)**:
  - `_find_next_or_submit_button` scopes the search to `[data-testid="dialog-content']` "so page buttons with the same text ... aren't matched instead", with exact texts `next`, `review`, `submit application`.
  - After each click, `_check_and_fix_errors` reads form errors, re-fills, and retries up to 3 times, then raises "Failed to answer questions ... with errors".
  - Success = submit clicked and no form errors.

  — [beatwad easy_applier_linkedin.py](https://github.com/beatwad/LinkedIn-AI-Job-Applier-Ultimate/blob/main/src/job_manager/linkedin/easy_applier_linkedin.py) (fetched via `gh api`)
- **Morrow (Naukri)**: it classifies the button before clicking, watches the network response of the apply call, runs a verified chatbot loop, and requires positive verification (text, marker, or reload marker). Otherwise the result is `ERROR`. Its outcome types include QUOTA_EXPIRED, NAUKRI_REFUSED, ABSTAINED, CHATBOT_TIMEOUT, EXTERNAL_SKIPPED, ALREADY_APPLIED and SESSION_EXPIRED. — [Morrow apply.py](https://github.com/GuptaSoujanya/Morrow/blob/main/naukri_bot/apply.py)
- **lordzohar (Naukri)**: counts applied when the click succeeds, with no post-submit check. It has a `handle_chatbot_drawer` that clicks the Save button when it is ready. — [lordzohar Naukri-Edge.py](https://raw.githubusercontent.com/lordzohar/Naukri-autoapply-bot/main/Naukri-Edge.py) (earlier notes); [Naukri-Recommended.py](https://github.com/lordzohar/Naukri-autoapply-bot/blob/main/Naukri-Recommended.py)
- **Commercial and user reports**:
  - A troubleshooting guide says LazyApply "applied" without submission happens after LinkedIn or Indeed UI changes or silent blocking. Its verification advice: check the platform's Applied list and whether the Apply button is still shown. This is a competitor's guide. — [LoopCV: LazyApply not working](https://www.loopcv.pro/guides/lazyapply-not-working)
  - Indie Hackers founders write that auto-apply tools "call it sent when they click submit" and that "a lot of applications never actually submit". I could not open the pages (HTTP 403); only the titles are seen. — [Indie Hackers post 1](https://www.indiehackers.com/post/most-auto-apply-tools-call-it-sent-when-they-click-submit-we-wait-for-the-employer-to-say-so-9a80f93e21), [Indie Hackers post 2](https://www.indiehackers.com/post/i-built-an-auto-apply-tool-then-found-out-a-lot-of-applications-never-actually-submit-7f7db77f96)

### Inferences
- FresherPilot already beats the click-equals-success bots on LinkedIn (path B). Its weak points sit exactly where it lets a general AI decide done/next on boards whose flows the playbooks do not model: Naukri drawer edge cases, Naukri external redirects, and Indeed transition pages.
- The Morrow design is the closest template: per board, pre-classify, act, read back, then a verifier with network plus DOM plus reload evidence, ending in a typed outcome.

### Gaps
- No primary source on how Simplify, LazyApply or Jobright verify submissions. Reddit threads I found in earlier rounds were second-hand or mirrors, and the Indie Hackers posts were not readable.

## 5. Root cause classes and a fix design that rules out each class

### Takeaway
Ten structural causes, each verified in code or logs, explain both "fails" and "false applied". The fix is one architecture rather than more regexes:
1. A per-board **state machine** with named states and expected transitions.
2. A per-board **ApplicationVerifier**, the only code allowed to emit `applied`, which needs positive evidence tied to this job and this attempt.
3. A **dirty-form / unsent-answer guard** before any click that leaves a step.
4. **Modal-scoped button choice** with per-board role maps instead of global label lists.
5. **Attempt memory**, so earlier failures change later verdicts.
6. **Typed failure codes** with bounded retries.

### Cited Findings
The cause classes, each with evidence and the fix that removes the whole class:

1. **Success comes from an action or an AI opinion, not from board evidence.** Evidence: section 1 paths A, D, F and G; 11 showAcp, about 19 title-only and 1 "Preparing review" false or unproven applied events (`autoapply.py:1314-1339, 1047, 1250`; `background.js:358, 586`). Fix:
   - `verify(board, job, attempt, snapshot, net)` returns `{confirmed, evidence}`. `report("applied")` is accepted only with a verifier evidence object, which is stored in `applications.json` and the log.
   - The AI may *propose* `done`. The server then runs the verifier and, when it fails, turns the result into `unverified`, which is parked as needs-check rather than applied.
   - Positive signals, from the sources above and our logs:
     - LinkedIn: the "Your application was sent" dialog or "Application submitted N ago" on the job page.
     - Indeed: URL `form/post-apply` plus on-screen confirmation.
     - Naukri: `saveApply` with `Applied to "<title>"` (title matched to the job), or the apply call 2xx and no `was not accepted`, or a reload showing `#already-applied`. Never `showAcp`.
     - Internshala: "Applied" button or `already applied` after reload.
     - Wellfound: "Undo" button.
   - Add a second asynchronous proof where available (Naukri or Indeed confirmation email, like the site pipeline's `mail.wait_confirmation`).
2. **No phase state, only booleans and history strings.** Evidence: `submitted`/`filled` reset per click (`background.js:383, 516, 525`); playbooks match `"Naukri Save" in history[-3:]` (`autoapply.py:1050, 1102, 1117`). Fix: an explicit per-attempt state (`JOB_PAGE → APPLY_CLICKED → QUESTIONS(n) → REVIEW → SUBMITTED → CONFIRMED | REJECTED`) kept server-side per attempt id. Each action declares the expected next states, for example "Save in chatbot → new bot message, or drawer closed, or saveApply". After each action the observed state is classified. An unexpected transition becomes a typed failure, never a fresh AI guess.
3. **Global, context-free button semantics.** Evidence: NEVER_CLICK bans "Save" and the prompt says "Never click Save (job)", while Naukri's chat submit is "Save" (`autoapply.py:979, 988`). The repeated-click rule treats Save as forward (`1236`). `is_submit` is a label regex that never matches Naukri's real submit (`1326`). Fix: per-board role maps keyed by structure, not label. For Naukri, `.chatbot_Drawer .sendMsg` = ANSWER_SEND, `#apply-button` = START, `#company-site-button` = EXTERNAL. For LinkedIn, `[aria-label="Submit application"]` = FINAL. The decider uses roles, and `is_submit` = role FINAL or the role that sends the last answer.
4. **Modal scope not enforced.** Evidence: `outside[:8]` page buttons are offered with a dialog open (`autoapply.py:1288`); pool adds 90 outside elements (`agent.js:117`); the AI pressed the page Apply behind the drawer 8 or more times (step log). Fix: while any dialog or drawer is open, only its own controls are clickable. Clicking outside requires that the modal is closed first, and an open modal with no recognised control is `needs_user`. beatwad scopes to `[data-testid=dialog-content]` for the same reason.
5. **Fill status asserted, not observed.** Evidence: `filled = true` after the filler regardless of result (`background.js:470`). The prompt says "ALREADY FILLED and all required fields have values" (`autoapply.py:1302`). Contenteditable and radio fills are not read back (`content.js:376, 505-515`). `emptyRequired` ignores contenteditable and ARIA controls (`agent.js:164-182`). Fix: the filler returns per-field `{committed, read_back}`, and the decider receives the true count of unverified or empty fields. The prompt text comes from that, never a fixed claim. Model this on Morrow's `write_contenteditable` (type, read back, insertText retry) and `radio.is_selected()`.
6. **No "unsent answer / dirty form" guard before a step-leaving click.** Evidence: the drawer had a typed answer, or an unanswered question, when the page Apply was pressed (step log, Natcare and Graduate Associate). Fix: a code-level guard before any click whose role is not ANSWER_SEND or FIELD. If the current modal has a non-empty unsent input, an unselected required group, or a send control enabled, refuse and return `send_answer`. The rule is generic ("never leave a step with unsent input"), not a Naukri patch.
7. **Late-rendering DOM read as "no question" or "done".** Evidence: the drawer draws 1-3 s after Apply and Save, handled only by fixed `wait` counts (`autoapply.py:1058-1065, 1117-1120`). Morrow's comments: question text, option labels and send-enabled state all paint after the drawer. Indeed "Preparing review" was taken as done. Fix: transitions wait on explicit conditions with timeouts, for example "bot message count increased or drawer closed" or "URL is post-apply". Snapshots taken while `busyReason()` is non-empty may not be used for a `done` verdict.
8. **"Already applied" trusted without attempt memory.** Evidence: path E runs mid-flow (`autoapply.py:1260`, `background.js:525`). Info Edge was rejected as incomplete, then "already applied" in the next run, then APPLIED (step log). Fix: per-job attempt ledger. When this job has a recorded REJECTED or incomplete attempt, "already applied" needs a stronger proof (reload plus marker plus no rejection text, or a confirmation email), else it becomes `needs_check`. Path E is only valid before START was pressed in this attempt.
9. **Routing decided too late (external jobs inside Easy Apply).** Evidence: 11 Naukri showAcp `done` events; `reclassify_after_landing` ignores board hosts (`route.py:216`). Fix: classify the button before any click (Naukri `#apply-button` vs `#company-site-button`, Indeed "Apply now" vs "Apply on company site"). Treat the board's own redirect interstitials (`/myapply/showAcp`) as `external_redirect` and hand off to the site pipeline, or skip, but never verify them as applied.
10. **Unbounded and untyped retries.** Evidence: Natcare and Graduate Associate were re-run 7 or more times with the same rejection. Morrow notes each Naukri Apply click spends a daily-quota slot even when the questionnaire fails. Fix: typed failure codes (`rejected_incomplete`, `external_redirect`, `unverified_done`, `answer_not_committed`, `modal_unknown`, `quota`). A per-job retry budget (for example 1 retry for `rejected_incomplete`, and only after the answer bank changed). The live loop and bulk runs read the ledger.

Also from the code:
- A 4x "same AI step" and 5x "same click" no-progress rule exists (`autoapply.py:1226-1245`). It is a symptom guard and does not replace expected-transition checks.
- `failures.classify` buckets 150 rows as "other", because outcomes are free text (`scripts.apply_health` output, Nov 24).

### Inferences
- Implementation order by false-applied impact:
  1. Verifier-gated `applied`: this alone removes paths A, D, F and G and the showAcp and "Preparing review" cases.
  2. Modal scope plus role maps plus the unsent-answer guard: removes "Apply clicked behind the drawer" on every board, not only Naukri.
  3. Observed fill status.
  4. Attempt ledger and typed codes.
  5. The state machine with expected transitions, which subsumes the history-string playbooks.
- A back-test is possible without new runs. Replay `autoapply_steps.jsonl` through the new verifier rules (URL plus reason) to estimate how many past "applied" rows would become `unverified`. From this audit: at least 11 showAcp, about 19 title-only saveApply, 1 Preparing review, 8 Internshala, 4 Wellfound "send gone" and 2 already-after-rejection. Then ask the owner to check those against Naukri's and Indeed's "Applied" lists.

### Gaps
- No live capture of Naukri saveApply success versus rejection pages, or of the apply-workflow network response, in this audit (read-only). Both are needed before writing the Naukri verifier. The next step is one dry observation in the owner's Chrome using network reading, without submitting.
- No source documents Indeed smartapply's post-submit "extra steps" DOM.
