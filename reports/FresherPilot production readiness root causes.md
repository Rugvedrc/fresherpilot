# FresherPilot fails by guessing, then believing itself

FresherPilot is not production-ready for one main reason. **Every layer turns uncertainty into a confident claim, and no layer is allowed to say "I don't know."** The step decider calls a job "applied" when an AI reads a page title. The form filler calls a field "filled" because its code ran. The career-site runner is told in its prompt to "never be stubborn" and to pick "the best row anyway". The UI shows "All running" because nothing reported a failure. Nine structural cause classes produce all the symptoms the owner reported, plus predictable ones they have not seen yet. They fall into three design defects. **Outcomes are asserted, not observed.** **A completion-over-correctness policy runs on perception that does not model questions, option lists or modal scope the way the page does.** **No single owner exists for attempt state, field decisions, system status or compute budget.** The damage is measurable:
- At least 45 logged "applied" events have no confirmation behind them: 11 Naukri company-site redirects, about 19 judged only on the page title, 1 Indeed "Preparing review", 8 Internshala "submitted once" and 4 Wellfound "form gone". Applied jobs never re-enter the queue (`fresherpilot/apply/autoapply.py:224-226`), so each false "applied" is a job lost for good.
- 23 Naukri radio questions were answered without the question ever being read.
- 27% of 712 career-site steps were AI plans that set nothing.
- On Nov 23, 3.27M tokens fell back to NVIDIA at about 15 s per page, because the apply runner and the cloud drain one unallocated Groq budget.

The fix is not more per-site rules. It is a small set of invariants, each enforced in exactly one place, so that a new board, widget or AI mistake ends as "unverified", "ask" or "paused" rather than as a false success:
1. Only a per-board verifier may emit "applied".
2. Every write is read back.
3. Code, not the model, decides when to abstain.
4. One shared reader builds every question from the browser's accessible name.
5. One chooser picks options, working from bound profile facts.
6. Buttons are judged by role and goal, not by their words.
7. Each attempt runs as an explicit state machine.
8. One status and power model drives every screen.
9. Compute scales with what changed, not with total data.

The order is four waves, each gated by offline tests (log replay, mock portals, saved fixtures) before any live run. Wave 1 is mostly deletions and gates and takes days. Waves 2-4 rebuild the form layer, the state model and the system layer.

## Nine cause classes behind every reported symptom

This synthesis rests on five read-only audits run on Nov 24 2026. Their inputs were:
- the code (line numbers from that day's working tree);
- 2,464 auto-apply outcome rows and 4,732 step decisions;
- 597 logged autofill answers;
- 80 career-site run logs and 712 runner memory steps;
- live timing of the running app.

No project file was changed, no application was submitted, and no credit was spent. Local evidence is cited as `file:line` or by log name, and external claims carry links. Two findings from the earlier reliability report have since changed. Text inputs now do get read back (`extension/content.js:354-387`). The web "Open" button no longer marks a job applied (`web/js/jobs.js:168`). The question-understanding and verification gaps below remain.

| # | Cause class | What it means |
|---|---|---|
| C1 | Outcomes asserted, not observed | "applied", "filled", "committed" and "running" come from an action having run, or from an AI opinion. They do not come from a positive signal read back from the page or the component. |
| C2 | Completion beats correctness | Prompts and code tell every layer to fill required fields whatever happens. Each unknown therefore becomes a question-blind guess. |
| C3 | Perception lacks page semantics | Questions are built without accessible-name rules. A partial window of options is treated as the whole list. Options and buttons are taken from outside the field or modal they belong to. |
| C4 | Free values and many matchers | The AI writes free text, and one of nine lenient matchers maps it onto a row. Facts are checked as a bag of words, not as bindings to typed profile facts. |
| C5 | Buttons judged by words | A global label list decides what "Save" or "Apply manually" means. The choice of entry route and the routing between pipelines are settled late, by vocabulary. |
| C6 | No explicit state or attempt memory | Phase is rebuilt from booleans and history strings. Earlier failures do not change later verdicts. Caches lock in whatever "moved the page". |
| C7 | Many owners per decision | Six decision makers act on one form field. Two answer engines have drifted apart. Six UI surfaces compute "what is running" each in their own way. |
| C8 | No authoritative system state or power model | The UI rebuilds status in the browser from telemetry. "Off" does not exist anywhere in the code. |
| C9 | Cost scales with total data and a shared budget | One small change rewrites 15 MB files and rebuilds the whole list. Timer loops redo the same work. Laptop and cloud drain one Groq quota with no allocation. Disk use has no limit. |

The owner's symptoms map onto these classes as follows. Each one needs at least two classes to occur, which is why fixing single examples has not stopped them.

| Owner's symptom | Cause classes | Strongest single piece of evidence |
|---|---|---|
| Naukri questions answered, then "Apply" clicked, "incomplete information", recorded as applied | C5, C3, C1, C6 | "Hiring Fresher SDET (Info Edge)", Nov 24. Rejected at 03:46; the AI pressed the page "Apply (aj)" at 03:49; the next run at 03:58 read "already applied" and recorded APPLIED (step log). |
| Naukri company-site jobs marked applied | C1, C5 | 11 "applied" events ended on `naukri.com/myapply/showAcp`, the redirect interstitial (step log). |
| Indeed applied without submitting | C1, C6 | The AI answered `done` on "100% Preparing review" (Nov 19, step log). |
| Career sites pick random dropdown rows | C2, C3, C4 | The GitLab country list was read as 8 rows, Afghanistan to Armenia, so "India is not one of the options" (`site_memory/Careers_gh_GitLab_8940982002.json`). On Allstate, "Yes" was replaced by "Pune" three times on one page (`logs/allstate_run3.txt`). |
| Career sites fill wrong details | C4, C7 | `engine.py:365` writes the first college into any school field. `engine.py:334-339` writes the home city into any "City" field. |
| Extension fills wrong answers | C3, C2, C4 | 23 Naukri radios arrived labelled `radio-button` and were all answered. ForceFill picks `opts[0]` and `g[0]` (`content.js:621-636`). |
| "Apply manually" chosen over "Autofill with resume" | C5, C7 | Buttons are sorted with newly appeared ones first, ahead of the preference order (`engine.py:641-653`). The plan cache replays the click. |
| Confusing UI | C8, C7 | The UI says company-site jobs "wait for you" (`now.js:50`), but the live loop applies to them and submits (`autoapply.py:799-801`, `site_apply.py:37-43`). |
| No in-UI off/on | C8 | Every loop is `while True` (`server.py:1946-1957`, `autoapply.py:822-829`). "Stop" pauses live apply for 30 minutes (`autoapply.py:849-863`). |
| Slow; CPU, memory, disk and token waste | C9, plus churn from C2/C6/C7 | 3.27M NVIDIA tokens on Nov 23. One verdict write costs 0.3 s of CPU while holding the GIL, plus a 14.6 MB rewrite. Chrome profiles take 0.97 GB. |

### Four cause classes in one Naukri application

The Naukri case shows how the classes stack.

Naukri's recruiter questions appear in a chatbot drawer. Each answer is sent by a `div.sendMsg` whose label is **"Save"**, and the last answer *is* the submission ([Morrow chatbot.py](https://github.com/GuptaSoujanya/Morrow/blob/main/naukri_bot/chatbot.py)). FresherPilot's global `NEVER_CLICK` list starts with `^\s*save\s*(job)?\s*$`, and the navigator prompt says "Never click: Save (job)" (`autoapply.py:979, 988-989`). So the correct send button is forbidden (C5).

While the drawer is open, the decider still offers eight buttons from the page behind it (`autoapply.py:1286-1289`). The page's own "Apply" is one of them (C3, no modal scope).

The extension sets `filled = true` after the filler runs, whatever happened (`background.js:470`). The decider then tells the AI that the "form on this step is ALREADY FILLED and all required fields have values" (`autoapply.py:1302-1304`). A contenteditable answer box is never read back (`content.js:373-377`), and `emptyRequired` ignores contenteditable fields (`agent.js:164-182`) (C1).

The AI does what it was told and presses the page "Apply". Naukri posts the application without the answers and replies "Your application was not accepted due to incomplete information". The next run sees an "Applied" marker. Because nothing records that this system's own previous attempt was rejected, path E records APPLIED (C6).

Nine Naukri jobs hit that rejection at least once. Four of them ended "applied". Natcare Walk-in and Graduate Associate were retried seven or more times, each ending at the same rejection. A maintained Naukri bot notes that **every Apply click uses up a slot in Naukri's daily quota, even when the questionnaire then fails** ([Morrow apply.py](https://github.com/GuptaSoujanya/Morrow/blob/main/naukri_bot/apply.py)). The retry loop is therefore not just wasted work: it spends a limited resource. A fix that only allows "Save" in Naukri drawers would leave modal scope, the asserted fill status and the missing attempt memory in place, ready to break the next board's flow.

## The system records what it intended, not what happened

### Seven paths lead to "applied", and only some need proof

The server's sink, `report()`, accepts any `applied` event from the extension. It then calls `applicant.set_application(uid, "applied")` and `visited.mark` without storing any proof (`autoapply.py:670-738`). The extension sends `applied` in two cases: when the step decider returns `done`, or when it returns `skip` with "already applied" (`background.js:432-439`). Seven paths feed those two cases:

| Path | How it reports applied | Proof required |
|---|---|---|
| A | The AI navigator answers `done`, returned unchecked (`autoapply.py:959-981, 1309-1339`) | None |
| B | After our own submit, a `CONFIRMED` regex matches up to 8,000 characters of whole-page text (`autoapply.py:983-987`) | Regex, scoped to the whole page rather than the dialog |
| C | The playbook `_SENT` regex matches (`autoapply.py:1027-1041`) | Regex |
| D | Success by absence: Wellfound's "form gone" and Internshala's "any snapshot after submit" (`autoapply.py:1047-1048, 1250-1251`) | None |
| E | An "Applied" marker counts whenever `not submitted and not filled` holds. Both flags reset on every click, so this check also fires mid-flow (`autoapply.py:1260-1264`, `background.js:516, 525`) | A marker, with no attempt history |
| F | A submitted Google Form turns a skipped board application into "applied" (`background.js:337-358`) | None for the board |
| G | A set-aside job resumed with Continue is reported "applied" (`background.js:585-586`) | None |

The logs show which paths were taken.
- **LinkedIn**: 158 via path B and 22 via path E. LinkedIn is the board where FresherPilot already beats the open-source bots.
- **Indeed**: 76 via path B, 18 via path E, and the one false `done` at "Preparing review".
- **Naukri**: 28 via path E and about 35 AI `done` answers. Their reasons include "The page title indicates Apply Confirmation and no form fields are present".
- **Internshala**: 8 via the path D "submitted once" rule.
- **Wellfound**: 4 via path D "form gone".

On Indeed, 53 of the 77 confirmations were recorded while the URL was still `form/review-module`, not `form/post-apply`. Indeed's own help says confirmation is an on-screen message after submitting ([Indeed Help](https://www.indeed.com/help/job-seekers/articles/204652920-applying-for-a-job-on-indeed?hl=en&co=US)). Some of those 53 are probably real, since the single-page app repaints before its URL changes, but none is proven.

The verdicts are also nondeterministic. The same Naukri showAcp page was judged `skip` on one run and `done` on another (Vyntics: `skip` at 17:33, `done` at 05:08). Those redirect pages never reached the site pipeline, because `route.reclassify_after_landing` ignores board hosts (`fresherpilot/apply/route.py:211-218`).

The career-site runner has the same split. `ai_page` counts `done` only when the page confirms it (`engine.py:1428-1440`). `ai_step` returns "applied" whenever the AI says done (`engine.py:1550-1551`). Its combobox path treats "a clicked option is the success signal" (`actions.py:725`). It ignores the return value of `set_text` and increments `sets` anyway (`engine.py:1349-1352`). It deliberately **skips the wrong-value check for every fallback pick** (`engine.py:1354`), which are exactly the riskiest picks. Read-back can also mistake typed filter text for a committed value. `snap.py:222` reads `el.value` of an input combobox, and `_field_shows` accepts containment in either direction (`engine.py:192`). A typeahead where text was typed but no row was chosen therefore looks filled.

Outside tools have the same failure.
- GodsScion's LinkedIn bot records success when the Submit click succeeds ([runAiBot.py](https://raw.githubusercontent.com/GodsScion/Auto_job_applier_linkedIn/main/runAiBot.py)).
- A competitor's troubleshooting guide says LazyApply reports "applied" without submitting after a UI change ([LoopCV](https://www.loopcv.pro/guides/lazyapply-not-working)).
- Indie Hackers founders write that auto-apply tools "call it sent when they click submit" ([Indie Hackers](https://www.indiehackers.com/post/most-auto-apply-tools-call-it-sent-when-they-click-submit-we-wait-for-the-employer-to-say-so-9a80f93e21); only the title was readable).
- Anthropic's computer-use documentation warns that the model "sometimes acts as if its actions succeeded without explicitly checking their results" and recommends confirming each step ([Claude computer use docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool)).
- Agent-E measured these silent "oblivious" failures at 12.8% of tasks. It was worst on form-heavy sites, at 27.3% success on Booking ([Agent-E](https://arxiv.org/html/2407.13032v1)).

### Booleans and history strings stand in for state

The extension's whole model of progress is two booleans, `submitted` and `filled`, reset per click (`background.js:383, 516, 525`). `submitted` turns true only for labels matching `submit|send application|finish` (`autoapply.py:1326`), so Naukri's real submit, labelled "Save", never sets it.

The playbooks find their place by matching substrings of recent history, such as `"Naukri Save" in history[-3:]` (`autoapply.py:1050, 1102, 1117`). No step declares what should happen next: "a new bot message, or the drawer closes, or saveApply". So an unexpected page goes to a fresh AI guess instead of raising an error. Fixed `wait` counts stand in for conditions (`autoapply.py:1058-1065`), and a snapshot taken while the page is busy can still produce a `done`.

Failure outcomes are free text: `failures.classify` puts 150 rows into "other" (`scripts.apply_health`, Nov 24). The runner keeps state between fields in module globals (`LAST_COMBO`, `PICKED_FALLBACK`, `CTX_REQUIRED`, `LEDGER` at `actions.py:292, 504-519`). It contains 150 `except Exception` blocks and 52 dated incident patches. That density of local guards is what a missing state model looks like.

### The fix: a verifier owns "applied" and a state machine owns progress

**Invariant 1: only `verify(board, job, attempt, snapshot, net)` may emit `applied`**, and it must return an evidence object (signal, URL, matched-text hash, time). That object is stored in `applications.json` and the log, and the UI shows it as a proof level.
- The AI may *propose* `done`. If the verifier fails, the result becomes `unverified` and is parked as needs-check, never applied. Paths A, D, F and G stop producing successes.
- **LinkedIn**: the "Your application was sent" dialog, or "Application submitted N ago" on the job page.
- **Indeed**: URL `form/post-apply` plus on-screen confirmation, with a bounded wait when Submit was pressed on `review-module`. A snapshot taken while `busyReason()` is non-empty can never produce `done`.
- **Naukri**: copy the two maintained bots. Success is `saveApply` showing `Applied to "<title>"` matched to this job's title. "was not accepted" means REJECTED. A saveApply navigation alone is not success ([Abhishek-Gharat apply_naukri_v2.py](https://github.com/Abhishek-Gharat/jobsearch/blob/main/apply_naukri_v2.py)). Corroborate with the apply-workflow network response (HTTP status and `validationErrors`) or a reload showing `#already-applied`. Anything else is "application outcome was not verified" ([Morrow apply.py](https://github.com/GuptaSoujanya/Morrow/blob/main/naukri_bot/apply.py)). `showAcp` is never success: it is `external_redirect`, handed to the site pipeline.
- **Internshala**: an "Applied" button after a reload.
- **Wellfound**: the "Undo" button.
- Where the board sends one, a confirmation email is a second, asynchronous proof, as the site pipeline's `mail.wait_confirmation` already does.

**Invariant 2: path E ("already applied") is valid only before this attempt pressed its first button, and only for a job with no recorded failed or rejected attempt.** Otherwise it needs a reload marker with no rejection text, or a confirmation email.

**Invariant 3: each attempt is an explicit state machine kept on the server per attempt id.** The states are `JOB_PAGE → APPLY_CLICKED → QUESTIONS(n) → REVIEW → SUBMITTED → CONFIRMED | REJECTED | EXTERNAL | UNVERIFIED`.
- Every action declares the states it expects next, and waits on conditions with timeouts.
- An unexpected transition becomes a typed failure (`rejected_incomplete`, `external_redirect`, `unverified_done`, `answer_not_committed`, `modal_unknown`, `quota`) with a retry budget. For example, `rejected_incomplete` gets one retry, and only after the answer bank changed. The Natcare seven-retry loop becomes impossible.
- For Naukri's chat, copy Morrow's progress detector, a tuple of (bot messages, user messages, radios, checkboxes, inputs, latest question). Copy also its 6-second wait for the send control to enable. Its comment records that answers inserted in one step "[were] left unsent and the application never confirmed: four of four such jobs failed" ([Morrow chatbot.py](https://github.com/GuptaSoujanya/Morrow/blob/main/naukri_bot/chatbot.py)).

This closes the class, not just the instances. A board that changes its flow, or an AI that hallucinates a confirmation, can now produce at worst `unverified`. It can no longer produce a lost job.

## Ordered never to leave a field empty, it guesses from half-read lists

### Guessing is written into the prompts and the code

The career-site planner prompt orders guessing: "NEVER BE STUBBORN about a list value … choose the closest equivalent row; if none is close, 'Other' / 'Not listed'; for a required field never leave it empty … The application must be completed and submitted" (`github_reader/applybot/plan.py:46-48`). Its DEFAULTS add "never use ask for these" and "never ask the owner" (`plan.py:179-185`). The code follows the same rule:
- `set_field`'s docstring says that if the control will not take a value, the runner should "pick the closest row (else Other / Not listed / the first row) and move on" (`engine.py:214-215`).
- `js_pick` keeps the top-scored row "anyway" even when its score is below 0.5 (`actions.py:787, 801-804`).
- `answers.match_option` carries the comment "never 'no match' for a required dropdown" and falls back to difflib at 0.72, then to 50% word overlap (`answers.py:63-79`).

The extension is worse. After every fill in auto-apply, `__jfForceFill` runs immediately: "never stop for a question" (`background.js:469-473`). It runs again on each repeated forward click, up to 8 times (`background.js:495-502`). ForceFill:
- gives every `type=date` field today's date (`content.js:586-587`);
- puts one canned sentence into every textarea;
- cycles numeric boxes through "0", "1", "2", "3", "NA" until the validator stops complaining (`content.js:594-605`);
- picks `opts[0]` for a select (`content.js:621-622`) and `g[0]` for a radio group (`content.js:636`);
- on non-LinkedIn pages, uses the whole document as its root (`content.js:553`).

The Naukri playbook clicks the first option starting with yes, interested, "I am", "I have" or available, whatever the question asks (`autoapply.py:1104-1107`).

An offline probe of the real matching functions, run on synthetic option lists, shows what this policy produces:

| Function | Wanted | Offered | Picked |
|---|---|---|---|
| `js_pick` | Yes | a city list | Hyderabad |
| `js_pick` | Karnataka | Kerala / Goa / Tamil Nadu | Kerala |
| `js_pick` | Bachelor of Engineering | Bachelor of Arts / Master of Engineering / Diploma | Master of Engineering |
| `match_option` | Male | Female / Prefer not to say | Female |
| `match_option` | No | Not Applicable / Yes | Not Applicable |
| `match_option` | Job portal | LinkedIn / Naukri / Employee Referral | LinkedIn |

Live runs confirm it. In `logs/allstate_run3.txt`, a "Yes" was replaced by "Pune" three times on one page. The runner then pressed on ("refused 3 times but the page shows no error"), and the portal answered "Errors Found".

The obvious defence is that the owner wants applications completed, and a blank required field blocks Submit. That goal is legitimate. Guessing is the wrong way to reach it. Research on structured output says the model cannot be trusted to abstain on its own:
- Groq's documentation says strict JSON mode guarantees "schema compliance but not semantic accuracy", and that the model "may otherwise hallucinate" on empty or unrelated input ([Groq structured outputs](https://console.groq.com/docs/structured-outputs)).
- The PhantomFill preprint tested an `insufficient_evidence` escape value on required fields. It rescued frontier models, but "all nine open models fabricate anyway, at 60 to 100%", which covers the gpt-oss and Nemotron family this project runs ([PhantomFill](https://arxiv.org/abs/2607.20492); a single-author preprint, not replicated).

Other tools show the alternative. GodsScion leaves unknown answers empty "instead of guessing". Morrow abandons on an unanswerable question. avid-autofill moved unreadable Workday dropdowns from "silently skipped" into a "Needs your answer" list ([avid-autofill PR #28](https://github.com/athervvidhate/avid-autofill/pull/28)). Fillo skips or pauses when confidence is low ([Fillo](https://github.com/CoolSpring8/fillo)). The cost of guessing shows up in Simplify. A hands-on review in Nov 2026 found it prefilled date of birth with the current date, guessed "How did you hear about us?" wrongly on all three Lever and Workday forms, and filled 0 of 6 LinkedIn Easy Apply fields ([hirepilot.co](https://hirepilot.co/simplify-extension-review-does-it-actually-work/)). These are the failures ForceFill is built to produce.

### The question, the options and the scope are misread before any answer

**Questions.** The extension's `labelFor` concatenates every label source it finds: `<label>`, `aria-labelledby` and `aria-label` (`content.js:91-102`). When these are empty, it falls back to "nearby container text", ahead of placeholder and title (`content.js:78-104`). The W3C accessible-name algorithm instead lets `aria-labelledby` win outright, then `aria-label`, then the host-language label, and never concatenates sources ([accname 1.2](https://www.w3.org/TR/accname-1.2/)). HTML-AAM puts `title` and `placeholder` after the labels ([HTML-AAM](https://www.w3.org/TR/html-aam-1.0/)).

The runner's `snap.py` uses a different order again: aria-label before labelledby, then an eight-step cascade down to geometry and test ids (`snap.py:53-109`). The same DOM can therefore produce two different questions in the two engines.

Radio groups fall back to the input's `name` (`content.js:159`). As a result, **all 23 Naukri radio questions in the autofill audit reached the AI labelled `radio-button`, and every one was answered.** The audit also shows:
- 21 Google Forms "Other response" boxes detached from their question;
- skill checkboxes sent as 15 separate fields;
- 45 repeated labels with no block index (From/To, Degree, University);
- 150 answers whose label had two words or fewer and no question mark.

**Options.** The runner's `read_combo_options` clicks, takes the first non-empty read of the visible rows, and closes. It neither types nor scrolls (`actions.py:270-289`). A list of 25 rows or fewer is then treated as complete (`engine.py:1341-1346`, `answers.py:188-190`), and the AI never sees more than 25 options (`plan.py:160`). This is the GitLab case: an 8-row window at the top of a 200-country list. The value "India" was refused three times, and the job took 19 steps.

The extension's `visibleOptions` takes every visible `[role=option]` on the page when the control names no popup (`content.js:394-400`). An open dropdown or a navigation menu can therefore supply another field's options. The extension also never clears `data-jf-id`, so once a custom combobox is registered it is never collected again. That is the code as read; it was not run. As a result, a refill after a validation error silently skips it (`content.js:270`). The extension prompt cuts options to 60 (`applicant.py:613`) and maps the model's free-text reply back onto the full list with difflib (`applicant.py:170-174`).

**Scope.** Two scope rules are missing. Modal scope is not enforced (`autoapply.py:1286-1289`; the `agent.js:117` pool adds 90 elements from outside the dialog). Page scope covers only listing URLs (`content.js:649`), so the "What" and "Where" search boxes on Indeed job pages were filled by the AI, four times each.

Research on web agents points the same way. The accessibility tree is the compact, task-relevant view of the DOM ([WebArena](https://arxiv.org/pdf/2307.13854)). Aligning the observation and action space alone raised WebArena success by 26.6 points ([AgentOccam](https://arxiv.org/html/2410.13825v2)). Keeping only the relevant accessibility-tree lines halved observation size with no loss ([FocusAgent](https://arxiv.org/html/2510.03204v1)). Grounding a plan onto the right element still trails oracle grounding by 20-25% ([SeeAct](https://arxiv.org/html/2401.01614v1)). One study disputes this and argues that planning, not grounding, is the main bottleneck ([Shlomov et al.](https://arxiv.org/html/2409.01927v1)). Here the dispute barely matters: the misbinding and wrong choices seen in the logs can be checked by code without any model.

### Nine matchers and free-text values turn near-misses into commits

The runner has at least nine option and field matchers and eight `_norm` functions. **Only `choose.pick` refuses ambiguity** ("several equal rows = ambiguous = never 'the first'", `choose.py:96-128`). It is wired only into the Workday multiselect path and `choose_fallback`. The others each end in an unsafe last resort:
- `best_option` matches a prefix with no word boundary, so 'India' becomes 'Indiana' and 'IT' becomes 'Digital Marketing' (`actions.py:434-450`).
- `_wd_add_one` clicks the first row of a category list (`actions.py:625`).
- `_degree_option` takes the first "bachelor" row, so "Bachelor of Arts" can win (`workday.py:142-152`).
- The alias groups make "Graduate" mean bachelor, which is wrong in US degree lists, where it means postgraduate (`answerbank.py:32-33`). They make "Indian Ocean" match India, and they treat "job portal", "LinkedIn" and "company website" as one answer (`answerbank.py:25, 40-41`).

The extension's AI returns `{id, value: string, needs_review}` with no option enum and no evidence field (`applicant.py:325-344`). That is exactly the shape PhantomFill shows open models fill with fabrications.

Fact checking is a bag of words. `_in_facts` passes a value when every word of three or more letters occurs somewhere in the profile and resume text (`plan.py:206-209`). Any college, city or employer the owner has ever had therefore passes for any school, city or employer field. Section context is missing, and the "profile corrections" layer rewrites fields without it right before every Next: the first college goes into any school-labelled field (`engine.py:365`), and the home city and state go into any "City" or "State" field (`engine.py:334-339`).

The answer bank's unanchored regexes, such as `e-?mail`, `phone|mobile|contact number`, `linked ?in` and `first name` (`answerbank.py:233-246`), predict symptoms the owner has not seen yet. A "Reference's phone number" or "Father's first name" box would get the owner's own value. A "How did you hear" question that mentions LinkedIn would get their profile URL. The same unrelated-field class shows up in AIHawk's issues: "Ethnicity is being put down instead of State" and "Incorrect Option Selection" ([AIHawk issue index](https://issues.ecosyste.ms/hosts/GitHub/repositories/feder-cr%2FAuto_Jobs_Applier_AIHawk/issues)).

### The fix: read like a screen reader, bind facts, choose like a human, abstain by code

**Invariant 4: one FieldSpec reader, a single JavaScript file injected by both `content.js` and `snap.py`.** It builds every field as `{fid, kind, question, q_source, q_conf, group/section, repeat_index, sub_label, required, options[{oid,text}], options_complete, constraints, value, error}`.
- `question` comes from the accessible-name algorithm. dom-accessibility-api implements it in browsers and passes 153 of 159 accname web-platform tests in Chrome ([dom-accessibility-api](https://github.com/eps1lon/dom-accessibility-api)). The runner can also use Playwright's ARIA snapshots, which expose role, name and expanded, checked and selected states ([Playwright ARIA snapshots](https://playwright.dev/docs/aria-snapshots)).
- Group context is attached for radio groups, checkbox groups and "Other" boxes.
- `q_source` ranks trust. Labelledby, aria-label, label and legend are high. Title and placeholder are medium. Nearby text and geometry are low. Name, id and test id count as no question at all.
- Options come only from the popup this control owns (`aria-controls`, or a popup diffed in after opening this control).
- `options_complete` is true only for a native `<select>`, a listbox whose scrollHeight is at most its clientHeight, or one whose `aria-setsize` equals the rows read.
- Modal scope and page scope are enforced. Inputs in `nav`, `header` or `[role=search]`, and `type=search` inputs, are not application fields.

**Invariant 5: one chooser, `choose_option(control, fact)`, used by every select, combobox, radio and multiselect path.** It follows the steps the owner described, mapped onto the WAI-ARIA combobox model ([WAI-ARIA APG combobox](https://www.w3.org/WAI/ARIA/apg/patterns/combobox/)):
1. Resolve the wanted fact to its canonical form before touching the page.
2. Open the popup and wait for `aria-expanded`.
3. Read the rows and judge whether the list is complete.
4. Classify the list type: country, state, city, school, degree level, yes/no, numeric range, source, EEO or skills.
5. When the list is partial or long, type a type-specific query, such as the first letters of the ISO country name, and re-read.
6. Pick with `choose.pick` and a per-list-type alias table. A global alias table is not allowed. A tie refines the query, and no fit means "Other" only when it is offered and the field is required. Otherwise the chooser asks.
7. Commit, then read the committed value back, excluding the typed filter text.
8. Record the query, rows, pick and read-back in a per-section ledger.

Every other matcher and every "best anyway" tail is deleted. This goes further than public frameworks:
- browser-use exposes "get dropdown options" and then "select by exact text" ([browser-use tools](https://docs.browser-use.com/customize/tools/available)).
- Skyvern's autocomplete types, waits and "picks the best text-similarity match", which is the same flaw as `js_pick` ([Skyvern forms](https://www.skyvern.com/docs/sdk-reference/browser-automation/forms.md)).
- Anthropic's documentation advises keyboard input for dropdowns ([Claude computer use docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool)).

None of them documents refusing ambiguous matches or reading the value back per field, so FresherPilot has to own those steps itself.

**Invariant 6: answers are bindings, not values, and abstention is decided by code.**
- **Typed profile.** The profile gets canonical forms: ISO country, an `education[k].level` enum, YYYY-MM dates. Owner-approved policy keys (current CTC = 1 when 0 is refused, joining immediately, source = "Company website") stay separate from facts.
- **Binding output.** For each field, the bank or the AI returns `{fact_key | policy_key | essay | ask, option_id, evidence}`. Groq's strict `json_schema` mode supports per-call enums ([Groq structured outputs](https://console.groq.com/docs/structured-outputs)), so option ids can be a per-field enum. Code resolves the key to a value and hands it to the chooser. This separates mapping from filling, as Skyvern does ([Skyvern forms](https://www.skyvern.com/docs/sdk-reference/browser-automation/forms.md)).
- **Abstention rules.** Code asks instead of filling when:
  - the question confidence (`q_conf`) is none;
  - the evidence is none on a factual intent;
  - the option list was incomplete;
  - the field is a legal or consent box.

  It asks the owner through Needs you or Telegram, and stores their answer as a new typed fact. Optional fields stay empty.
- **Section-aware validation.** It replaces `_in_facts`: a school field in education block k must equal `education[k].institution`, and a work-block city comes from `experience[k].location`.
- **Pre-submit diff.** The profile-corrections layer becomes a diff of committed values against bindings, run before Submit, and a mismatch blocks Submit.
- **Deletions and what replaces them.** ForceFill's `opts[0]`, `g[0]`, today's date, the canned essay and the value cycling are deleted, along with the Naukri yes rule and the "never stubborn" and "never ask" lines. ForceFill is replaced by a validation-repair step: read the error text, turn it into a constraint, and re-ask for that one field.

The class cannot come back because a new widget or a misread label now ends at VerifyFailed or "ask". It never ends in a neighbouring row.

## Buttons are judged by their words, and six engines fight over each field

### Context-free button vocabularies decide entry, navigation and routing

Button meaning comes from global regexes with no context.

**Navigation.** `NEVER_CLICK` bans "Save", but the rule for repeated clicks treats `^(save|done|update|apply)$` inside a dialog as a forward button (`autoapply.py:1233-1241`), and the Naukri playbook clicks Save. Three layers disagree on one word. `NEVER_CLICK` also holds unanchored substrings such as `share`, `message`, `follow`, `block` and `register` (`autoapply.py:988-993`). That predicts refusals the owner has not seen yet: "Register your interest", "Share your resume", or any button on a Blockchain job.

**Entry choice.** On career sites, entry choice is vocabulary plus ordering. `APPLY_WORDS` is a fixed list (`classify.py:18-19`), so "Upload resume" or "Autofill from CV" never become candidates, while "Apply manually" still matches `\bapply\b`. Candidates are sorted with buttons that "just appeared" first and the preference order second (`engine.py:641-653`), so a manual button that renders late wins. An entry dialog over a page with a file input is classified as "form" (`classify.py:92-93`). It then goes to a planner prompt that has no entry policy and says "fill EVERY empty required field… END THE SAME PLAN with the click that moves on" (`plan.py:28, 37-38`). That favours "Apply manually", and a code comment confirms it happened on Workday (`engine.py:1259-1260`). The plan cache then replays the click (`plancache.py:5-9, 146`).

**Routing.** Routing between pipelines is also settled late. Naukri's `#company-site-button` and Indeed's "Apply on company site" are found only at run time, which is how 11 showAcp redirects reached the Easy Apply verdict. Morrow classifies the button before clicking and skips external ones as `EXTERNAL_SKIPPED` ([Morrow apply.py](https://github.com/GuptaSoujanya/Morrow/blob/main/naukri_bot/apply.py)). The beatwad LinkedIn bot scopes its button search to the dialog, "so page buttons with the same text … aren't matched instead" ([beatwad easy_applier_linkedin.py](https://github.com/beatwad/LinkedIn-AI-Job-Applier-Ultimate/blob/main/src/job_manager/linkedin/easy_applier_linkedin.py)).

### Too many owners per decision

A career-site form field can be set by up to six decision makers, in this order (`engine.py:606-618, 1268-1277, 290-397`):
1. the Workday program;
2. the AI page planner;
3. the rules engine with the answer bank;
4. the AI step;
5. the plan-cache replay;
6. the profile-correction overrides.

They fight. In `logs/ncr_dry1.txt` the override forced "I agree" over the AI's "No" three times. In `logs/portal_run2.txt` a fallback wrote "LinkedIn" and the AI's check refused it more than 10 times in 150 s, until the page was declared stuck.

Across 712 memory steps, **190 (27%) were "AI plan: 0 fields set, 0 ticked"**, 82 more were "I did not press Save and Continue", and 38 were plans refused before the click. That is churn between planner, validators and executor, not a weak model, and every turn of it costs apply tokens.

Two prompts contradict each other. `answers.AI_SYSTEM` says the value must be "EXACTLY one of the given options … return '' and needs_review" (`answers.py:134-139`), while `plan._CORE` says "never leave it empty". The planner even contradicts itself on salary ("enter 1", `plan.py:142`, against "current CTC 0 … if refused use 1", `plan.py:184`).

The two answer banks have drifted. The runner's copy gained salary-currency and start-date rules on Nov 24 that the extension's copy lacks (`github_reader/applybot/answerbank.py:298-303` against `fresherpilot/apply/answerbank.py:297`).

The plan cache stores what was *planned*, not what was committed. It counts a page as good when the plan "clicked and not failed_sets" and keeps it for 60 days (`plancache.py:24, 153-174`; `engine.py:1457`). A wrong value the portal accepts is therefore replayed on every later job at that portal.

### The fix: roles by structure, entry by goal, one owner per field

**Invariant 7: each board has a role map built from page structure, not labels.**
- Naukri: `.chatbot_Drawer .sendMsg` = ANSWER_SEND, `#apply-button` = START, `#company-site-button` = EXTERNAL.
- LinkedIn: `[aria-label="Submit application"]` = FINAL.
- `is_submit` means role FINAL, or the role that sends the last answer.

While a dialog or drawer is open, only its own controls can be clicked, and an open modal with no recognised control is `needs_user`. A code-level **dirty-form guard** refuses any click that leaves a step while an input is unsent, a required group is unselected, or a send control is enabled. That one generic rule removes "Apply clicked behind the drawer" on every board. Routing is classified before the first click, and board interstitials such as `/myapply/showAcp` are `external_redirect`.

**Invariant 8: entry choice is a closed enum ranked by goal.**
- **Classes.** Every entry-like button is classified as `resume_autofill`, `reuse_last_application`, `guest`, `manual`, `create_account`, `sign_in`, `social_apply` or `save_draft`. Rules handle known wordings, and an enum-output AI classifier handles new ones, so text order never decides.
- **Ranking.** The ranking is "fastest path that keeps the data correct": resume autofill, then reuse last application, then guest, then manual. Account flows go to their handlers, social apply is used only with a live session, and save-draft never.
- **Enforcement.** `check_plan` refuses a plan that clicks a lower-ranked entry while a higher one is visible.
- **Cache.** The cache stores the entry *class*, not the click.

This also covers related cases the owner has not met yet: skipping "Use my last application", choosing "Create account" over "Continue as guest", and pressing "Save as draft".

**Invariant 9: each field has one decision owner.** The pipeline is bind, then choose, then verify.
- The Workday program and the planner may only propose bindings.
- `brain.decide`'s fill path and `ai_step`'s "done means applied" are removed.
- The overrides become the pre-submit diff.
- The plan cache stores the committed read-back value and the query that found it, and an entry is invalidated on VerifyFailed or on a review-page mismatch.
- The answer engine becomes one module, copied byte for byte to the reader repo, with a parity test that fails when the two copies differ.

## Nobody owns system state, so the UI guesses and nothing turns off

### Six screens compute "what is running", and "off" does not exist

The UI rebuilds status in the browser by polling `/api/status`, `/api/pipeline` and `/api/autoapply` every 1.8-4 s, plus `/api/today` every 6 s (`core.js:178, 222`; `now.js:146`). At least six places derive "what is running" by their own rules:
- the header chip (`shell.js:49`);
- the run pill;
- the Now page headline and its Apply station;
- the Applying page's live card;
- the extension popup.

**Green is the default branch, not a check.** "All running" appears whenever nothing is busy (`shell.js:49`), and "Everything is running" is the fall-through (`now.js:48-50`). Yet in the live probe the laptop was reading no boards, and `/api/status` carried no cloud-sync health.

"Extension alive" has two definitions. Now uses `ext_poll_s <= 90`, while `/api/today` uses `ext_seen_s < 600`. The live probe showed `extension_ok = False` (ext_seen 1,202 s) while the extension was polling at that very moment (`now.js:34`, `server.py:1674-1679`).

The copy contradicts behaviour on the most consequential action. The UI says "Company-site jobs wait for you in Jobs" (`now.js:50`) and "Apply to new Easy Apply jobs automatically" (`apply.js:101`). In fact `live_tick` takes jobs whose `apply_mode` is easy *or* site (`autoapply.py:799-801`), and the runner submits for real on every portal by default (`site_apply.py:37-43`).

The Stop toast says "Nothing else will be applied" (`shell.js:42`), but Stop pauses live apply for only 30 minutes (`autoapply.py:750, 849-863`), while readers, AI checks, cloud sync and the Gmail watcher keep running. Every background loop is `while True` (`server.py:1946-1957`, `autoapply.py:822-829`). The runner tracks one `_proc` that each new job overwrites, although a finished job's window can stay open (`site_apply.py:163-168, 189`). Stop therefore kills only the newest runner, and a hard kill of `main.py` orphans the rest.

Failures are flattened. Four of the eight newest failed rows read "Needs a look", while their stored detail says "The Chrome window was closed…" or "This page is a different job…" (`server.py:1507-1529`). The activity feed exists only in browser memory, so a reload empties it (`core.js:167-219`).

Mature automation tools solve this with a server-side status model.
- **Healthchecks** gives every component states such as up, late, down or paused, based on its last-success time and a grace period ([Healthchecks docs mirror](https://healthchecks.sre.cfainstitute.org/docs/configuring_checks/)).
- **Zapier** keeps a persistent run history and separates "held" runs, which wait for a human, from errored runs, with replay ([Zapier Zap history](https://help.zapier.com/hc/en-us/articles/8496291148685)).
- **NN/g** puts it plainly: "A lack of information often equates to a lack of control" ([NN/g](https://www.nngroup.com/articles/visibility-system-status/)).
- **Carbon** requires that a status be shown with icon, shape, colour and label together ([Carbon status pattern](https://carbondesignsystem.com/patterns/status-indicator-pattern)).

### The fix: one status model, a real power state, and an always-on launcher

**Invariant 10: `GET /api/system` is the only source of status.** It returns `{power, components[{name, state: running|idle|paused|late|down, since, last_ok_at, last_error, next_at}]}`.
- The components are cloud sync, AI check, applying, extension (one definition, `poll_seen`), company-site runner, Gmail watcher and power.
- Grace periods follow Healthchecks. Cloud sync runs every 3 minutes, so it is late at 6 and down at 15.
- Every surface reads only this object: header, Now, Applying, popup and Telegram `/status`. No state is ever green without a timestamp.
- Persistent server-side events (`GET /api/events?since=`, or FastAPI's built-in SSE since 0.135, with 0.141.1 installed ([FastAPI SSE](https://fastapi.tiangolo.com/tutorial/server-sent-events/))) replace the polls and the feed rebuilt in the browser.
- "Needs you" means held items with the exact question and a typed input. "Didn't go through" means errored items with their real detail and a Retry button.
- "Applied" carries its proof level from Invariant 1.
- Live-apply copy is generated from the actual configuration. Until there is a separate, explicit switch for company sites, the honest options are to rewrite the copy or make the loop Easy Apply only.

**Invariant 11: a persisted three-state power model.**
- **Running**: everything works as now.
- **Paused**: FastAPI stays up and serves the page, so Resume is always one click away. Every loop checks a power gate, `/api/autoapply/pending` returns nothing, every tracked runner and its Chrome is killed (a set of handles, not one `_proc`), the Gmail watcher's stop event is set, and Fetch returns 409.
- **Off**: the app pauses, flushes, replies to the page, then sets uvicorn's `should_exit`. Runners live in a Windows Job Object with `KILL_ON_JOB_CLOSE`, so no Chrome survives the parent ([Microsoft Job Objects](https://learn.microsoft.com/windows/win32/procthread/job-objects)).

The state is saved in `power.json`, and the app restarts in the saved state, so a crash or reboot never silently resumes applying. Syncthing's `--paused` flag ([Syncthing CLI](https://docs.syncthing.net/users/syncthing)) and LM Studio's persistent server on/off switch ([LM Studio 0.3.5](https://lmstudio.ai/blog/lmstudio-v0.3.5)) set the precedent.

The cloud Worker keeps reading by default, because the project goal is never to miss a job. "Also pause Telegram alerts" is a separate checkbox, and it needs a new authenticated Worker endpoint, since today only the Telegram `/stop` command sets `alerts_off` (`cloud/src/index.js:1565-1566`).

Turning the app on from Off needs a process that is not the app. That is how Ollama's and Docker Desktop's tray apps work ([Ollama Windows](https://docs.ollama.com/windows); [Docker Resource Saver](https://docs.docker.com/desktop/use-desktop/resource-saver)). The recommended launcher is a small `pythonw` tray built on pystray ([pystray](https://pystray.readthedocs.io/en/latest/usage.html)), started at sign-in. It owns `main.py` inside the Job Object. Its icon mirrors `/api/system`. It serves a token-protected `127.0.0.1:8010/{status,start,stop}` with CORS limited to the app and extension origins, so the already-open page and the popup can show "Turn on". It reuses the pid and health-check logic of `scripts/keep_running.py`, without the restart-forever behaviour.

A per-user `fresherpilot://start` URL protocol under HKCU ([Microsoft URI schemes](https://msdn.microsoft.com/en-us/library/aa767914.aspx)) is the fallback when the tray has been quit. It must accept only the fixed verb "start". Chrome native messaging is the last choice. It needs a new permission and a registry entry ([Chrome native messaging](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging)), and it carries an unverified risk that the host's job object kills the app it starts. Breakaway is ignored with `DETACHED_PROCESS` ([Process Creation Flags](https://learn.microsoft.com/windows/win32/procthread/process-creation-flags)).

## Cost scales with total data and one unallocated AI budget

The heaviest cost is tokens, not files. Since Nov 10, **92% of the laptop's AI tokens went to applying**: 11.3M of 12.3M, with `apply_fields` alone at 7.6M over 2,071 calls averaging 3,451 input tokens. The laptop made only 224 job-facts calls, because it imports cloud verdicts. Duplicate judging is not the problem.

The cloud spends the **same Groq keys** (`deploy.py:226`): 9.67M tokens in 7 days, 0.74-2.07M a day. It has a **22.6% call-failure rate (2,028 of 8,972)** and only **2.7% cache hits** on job facts. Groq's published per-model limit is 200K tokens a day, and cached tokens do not count against it ([Groq rate limits](https://console.groq.com/docs/rate-limits)). Four keys times three models is a ceiling of roughly 2.4M a day. On apply-heavy days the two sides exceed it, and the overflow went to NVIDIA nemotron (**3.27M tokens on Nov 23**) at about 15 s per page plan instead of 2-4 s.

The planner prompt then defeats Groq's prefix cache. It puts the job-specific `GOAL:` line before the static candidate facts (`plan.py:175`), and Groq caches only exact prefixes, "static content first, dynamic last" ([Groq prompt caching](https://console.groq.com/docs/prompt-caching)). The laptop does not even log cached tokens.

The data path does work proportional to all the data on every change.
- **Verdicts file.** `llm_verdicts.json` holds 52,668 entries, but **only 4,868 (9.2%) belong to live jobs**. Each `_update_cache` re-reads and re-parses the whole 14.6 MB file, then dumps it with indentation: about 0.3 s of CPU while holding the GIL, plus a 14.6 MB write, per AI chunk and per cloud sync (`llm_filter.py:331-342`).
- **List rebuild.** Any write changes a file mtime inside `_pack_key`, which throws away the packed list (`server.py:1043-1045`). A rebuild takes 2.03 s cold or 0.45 s warm. Of the 0.80 s profiled, 0.61 s is `cached_verdict` re-running `decide()` for every job.
- **Event-loop stalls.** `logs/lag.txt` records 289 stalls between Nov 19 and 24 (median 0.9 s, p90 2.0 s). `write_atomic` is on the stack in 80 of them.
- **The UI's list endpoint.** `rejected=false` takes **2.8 s**, against 0.088 s for the `slim` variant, because its memo is checked by object identity (`server.py:1068`).
- **The live loop.** `live_loop` ticks every 5 s. Each tick parses `autoapply_prefs.json` twice and re-reads all of `autoapply_log.jsonl`. It also re-examines every fresh job the AI rejected, because only jobs it started are remembered, which comes to about 4,300 times per job over 6 hours (`autoapply.py:746, 767-829`).
- **Disk.** It has no limit: 0.97 GB of Chrome profiles, an unrotated 2.3 MB lag log, 15+ generations of app logs, and growing JSONL files.

At idle the process uses about 5% of one core and 221-326 MB of memory.

One expected cost turned out small. Launching a fresh Python, Playwright and Chrome per site job costs about 2.8 s, against 0.22-0.27 s for a new context inside a running browser. That is small next to 6-15 s per AI page.

**Invariant 12: cost follows change.**
- **AI budget.** One token router, shared by laptop and cloud, records tokens per key and model per day (both sides already log them). It allocates by priority: job checks for alerts first, Easy Apply decisions second, company-site planning third. It reads `x-ratelimit-remaining-tokens` before each call instead of discovering the limit through 429s. Keys are split by role, for example two for the cloud and two for the laptop.
- **Prompt caching.** Prompts are reordered so the static rules and candidate facts come first, and `cached_tokens` is logged.
- **Data, first step.** Verdicts no live job references move into the archive (14.6 MB to about 1.4 MB). The cache merges in memory when the file's mtime is unchanged. `decide()` is memoised per facts key and prefs mtime. The `rejected=false` memo is keyed on `_pack_key`. `cloud_sync` uses `load_cache_shared()`, and `live_loop` remembers every job it examined, keyed by verdict version.
- **Data, then SQLite.** Jobs, verdicts and marks move into a per-user SQLite database in WAL mode, which allows concurrent readers alongside one short writer ([SQLite WAL](https://www.sqlite.org/wal.html)). A `list_rows` table holds the packed rows, behind a facade with dual writes for a week, because every module and several scripts read these files today.
- **Events.** An in-process event bus plus one SSE stream replaces the 5 s and 20 s loops and the browser polls.
- **orjson.** It is already installed and cuts the dump of the jobs file from 59 ms to 20 ms. It holds the GIL for the whole call ([orjson](https://github.com/ijl/orjson)), so it is a constant-factor gain, not a root fix.
- **Retention and browser reuse.** Logs and lag files rotate by size, old shots and failure folders are deleted after 14 days, and the Chrome caches are cleared. A persistent browser worker comes last.

There is also an inference worth testing: fixing C2, C6 and C7 cuts tokens as much as the router does. The 27% of AI plans that set nothing, plus the refused and retried plans, are paid for out of the same `apply_fields` budget.

## Four waves, each gated by offline tests before live use

The order follows irreversibility. A false "applied" loses the job permanently. A guessed answer goes to an employer and cannot be recalled. Both outrank architecture.

Every acceptance test below runs without touching a live site. Some rely on `scripts.test_portals`, which today makes real AI calls. Giving it a recorded-response mode, which caches AI replies by prompt hash, makes those tests deterministic and free. That is an inference, but cheap to build.

The mock portals (`tests/mock_portals/`) already provide the harness. What they lack is the failure cases from the logs, so each case below becomes a fixture before the rule that fixes it changes. The earlier reliability audit found that skipping this step had regressed one page while patching another.

| Wave | Work (cause classes closed) | Offline acceptance test | Live gate |
|---|---|---|---|
| **1. Stop false outcomes and blind guesses** (days) | Verifier-gated `applied` with an evidence object. The AI's `done` becomes `unverified`. Paths D, F and G are deleted. Path E is valid only before START and with no recorded rejection. showAcp = `external_redirect`. Busy snapshots can never be `done` (C1, part of C6). Modal scope plus the dirty-form guard (C3, C5). Deletion of the ForceFill guesses, the `js_pick` and `match_option` tails, `best_option`'s substring match, `texts[0]`, `_degree_option`'s first hit, the Naukri yes rule, and the "never stubborn" and "never ask" prompt lines. They are replaced by "ask if required, skip if optional" plus an owner-approved policy table (C2). A `q_conf` gate plus the page-scope filter (C3). Honest live-apply copy, Stop that stays stopped until Resume, real failure detail (C8). Speed quick wins: verdict pruning, in-memory merge, `decide()` memo, the `rejected=false` memo, the live-loop tried set, static-first prompts with `cached_tokens` logged, a laptop/cloud key split (C9) | **Outcome replay.** A new `scripts/replay_outcomes.py` runs `autoapply_steps.jsonl` through the verifier rules. The 11 showAcp rows, about 19 title-only saveApply rows, the 1 Preparing-review row, 8 Internshala rows, 4 Wellfound rows and 2 rows after a rejection all become `unverified`. **Fixtures.** Naukri saveApply "Applied to <title>" → confirmed. "was not accepted" → `rejected_incomplete`. Indeed "Preparing review" → never done. A Naukri drawer mock (send labelled "Save", page Apply behind it) sends the answer and never clicks the page Apply. **Matchers and labels.** The matcher probe table returns no match for all six rows. An 8-row window of a 200-country list ends in typing "Ind", then picking or asking, never Algeria. A Yes/No question beside a city list never picks Pune. Replaying `autofill_audit.jsonl` labels blocks all 23 `radio-button` questions and all 8 What/Where boxes. **Speed.** A verdict write takes under 30 ms. `rejected=false` answers in under 0.15 s. A warm list rebuild takes under 0.15 s. The live loop calls `decide()` zero times per tick for an unchanged verdict version | The owner checks the replayed `unverified` list against Naukri's and Indeed's Applied lists, and genuinely unapplied jobs re-enter the queue. Then one dry Naukri questionnaire and one dry Indeed review in the owner's Chrome, with network capture |
| **2. Give the form layer page semantics** (1-2 weeks) | A shared FieldSpec reader built on dom-accessibility-api, the same file for both engines: groups, sections, repeat index, options read from the control's own popup, `options_complete`, and `data-jf-id` cleared on every collect (C3, part of C7). `choose_option` steps 1-8 as the only chooser, with per-list-type alias tables (C4). Bindings to typed profile facts with a per-field option-id enum. Section-aware validation replaces `_in_facts`, and the profile corrections become a pre-submit diff (C4, C7). One answer engine with a byte-parity test (C7) | **Real DOM.** Capture outerHTML fixtures first: today's fixtures are hand summaries, not DOM. Use LinkedIn, Naukri drawer, Indeed smartapply, Google Forms, Workday and Greenhouse pages. Run the reader on them in headless Chrome. Both engines must produce identical question strings, and every radio group must carry its question. **Mock portals with new cases.** A virtualised list, a select-only list with type-ahead, react-select, a radio label leaking into its options, "Graduate" in a US degree list, Male missing from a partly read list, and a source question with a LinkedIn alias. Each case either picks correctly with read-back or asks. **Bindings.** In a 3-education plus 3-work mock, a work-block City equals `experience[k].location`. A "Reference's phone" box never receives the owner's phone. The parity test fails when one bank copy changes | Dry runs on 3 real portals of different ATS types. Then compare the review page's committed values with the bindings, which gives the first measurement of wrong values per field |
| **3. Explicit state, roles and entry policy** (1-2 weeks) | Per-board role maps and a per-attempt state machine with expected transitions and condition waits, including Morrow's progress tuple for the Naukri chat (C5, C6). An attempt ledger with typed failure codes and retry budgets feeding `failures.classify` (C6). An entry-class enum with goal ranking enforced in `check_plan`, and button routing classified before the first click (C5). One decision owner per field. `brain.decide`'s fill path and `ai_step`'s done-means-applied are deleted. The plan cache stores the committed read-back and the query, and is invalidated on VerifyFailed (C7) | **Transitions.** Unit tests on transition tables. Injected unexpected transitions end as typed failures, never as AI guesses. **Log replay of codes.** Replaying the outcome log through the coder shrinks "other" from 150 to near 0, and a Natcare-style rejection cannot repeat more than once. **Entry.** An entry-dialog mock with "Autofill with resume", "Apply manually" and "Use my last application" in every order and render delay chooses `resume_autofill` every time, and the cache stores the class. **Single owner.** A `portal_run2`-style conflict fixture resolves in 2 attempts or fewer, with one owner | Five dry company-site runs with no more than 10% AI plans that set nothing (against 27% now). Then switch live per ATS after N clean dry runs |
| **4. System truth, power and cost at scale** (2+ weeks) | `/api/system` with Healthchecks-style states, persistent events and SSE, one Needs-you list and one Failed list (C8). The power model: Running/Paused/Off persisted, a power gate in every loop, a tracked runner set inside a Job Object, the tray launcher with its token-protected endpoint, and the `fresherpilot://` fallback (C8). The shared token router in D1 or a Worker endpoint, the SQLite WAL store behind a facade with dual writes, retention, and later a persistent browser worker (C9) | **Status contract.** Tests with fake clocks: cloud sync moves to late at 6 minutes and down at 15, and no green state appears without `last_ok_at`. **Power.** Pause stops every loop's tick counter within 5 s and leaves 0 runner and Chrome children. A restart with a paused `power.json` comes up paused. Off leaves no python or chrome descendants. The launcher's "Turn on" brings `/api/health` up. **Router.** Replaying Nov 23's `ai_usage.jsonl` through a router simulator keeps job checks unstarved and apply calls on Groq within their allocation. **Storage.** A SQLite verdict write takes under 1 ms on a benchmark. Idle CPU stays at or below 1% over 5 minutes | One day of normal use. Compare the UI's counts with Telegram and the boards' Applied lists, and check NVIDIA's share of apply tokens |

Several facts are still unknown and change the details, though not the order.
- No page text was logged, so it is not known how many of the ~19 title-only Naukri "applied" events and the 53 Indeed review-page confirmations were real. The replay, plus the owner checking the boards' Applied lists, settles this.
- How often a wrong value was actually *submitted* is unmeasured, because portals do not echo answers back. The Wave 2 review-page capture is the first instrument for it.
- Naukri's drawer selectors and saveApply wording come from two 2026 open-source bots, not from a live capture here.
- It is unverified whether Workday, Taleo and SuccessFactors expose `aria-controls` and `aria-selected` correctly, so the geometry fallback must stay for portals that don't.
- The cost of an accessibility-tree snapshot, the SQLite gain and the prompt-cache gain are projections.
- The "fabrication at 60-100%" figure comes from one unreplicated preprint. Even so, the conclusion that code, not the model, must decide when to abstain does not depend on its exact number.

## Conclusion

The owner's examples look like a dozen separate bugs. They are one habit applied everywhere: whenever the system is unsure, it picks the answer that keeps the flow moving and then trusts that answer. Every earlier patch made one guess better, for example Indonesia for India or "Citizen" for Finland. None removed the permission to guess or added a check on the guess, so the class kept producing new examples. Text inputs already got read-back, and the runner's `choose.pick` is already stricter than anything the public frameworks document. Both stayed local because other layers are allowed to skip them: `engine.py:1354` turns verification off exactly for fallback picks. The decisive change is therefore organisational, not algorithmic. Each concern needs one owner, and each owner needs an explicit "I don't know" outcome: applied belongs to the verifier, field values to the chooser, attempt progress to the state machine, status and power to `/api/system`, and the token budget to the router.

That reframes production readiness. The system can never be complete for every portal, so the target is a system whose failures are honest: `unverified` instead of applied, "ask" instead of a neighbouring row, "paused since 14:05" instead of "All running". This also makes the owner's speed complaint mostly a correctness problem. Fewer guesses mean fewer refused plans and retries, which means fewer apply tokens and less NVIDIA fallback. The token router and the prompt reordering then turn the Groq budget the system already has into speed.
