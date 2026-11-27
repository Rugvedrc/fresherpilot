# Question understanding and page-choice decisions: root causes of wrong, blind and random autofill

Method: a read-only audit of extension/content.js, background.js, agent.js, fresherpilot/apply/applicant.py, answerbank.py, autoapply.py, server.py `/api/autofill`, and github_reader/applybot/{snap,classify,engine,plan,answers,answerbank,plancache}.py. I also ran a masked aggregate analysis of `users/54502d27b483/autofill_audit.jsonl`: 170 autofill requests and 597 answers, 2026-11-17 to 11-24. Only labels, types and counts were printed, never values. The script is at C:\Users\RUGVED\AppData\Local\Temp\claude\cd538a3d0c8604c6\d8a04580-2fc8-46bd-b0c1-c14b7bb05884\scratchpad\audit_stats.py. On top of that came 15 web lookups. Nothing in the project was modified. Code citations are `file:line` as of 2026-11-24. Project-internal evidence has no URL, so its "source" is the file and line.

Correction to the earlier note (research_notes/FresherPilot real world reliability/extension_autofill.md Q1/Q3): text inputs now DO get InputEvent, FocusEvent, `el.blur()` and a read-back (`setAndVerify`, content.js:354-387). Radios, checkboxes and combos return truthful results (content.js:479-528). The verification gap has narrowed. The question-understanding gap described below has not.

## Q1. How content.js (and the runner's snap.py) derive question text and options, and where it goes wrong

### Takeaway
The extension does not compute an accessible name. It concatenates every label source it finds (`<label>` + aria-labelledby + aria-label). When those are empty it falls back to "text of a nearby container", then placeholder/title/name/id. Radio and checkbox groups fall back to the input's `name` attribute. Nothing measures how trustworthy a label is, and a field with no real question is still sent to the AI and answered. The real log shows this at scale: all 23 Naukri radio questions reached the AI labelled only `radio-button` and were all "filled". Downstream, a question-blind "force fill" overrides every abstention. Those two facts explain "doesn't know the question, fills randomly".

### Cited Findings
**Label extraction (extension)**
- `labelFor` pushes ALL of `el.labels`, the `aria-labelledby` targets and `aria-label` into one string and joins them (content.js:91-102). The W3C algorithm instead says aria-labelledby wins outright (step 2B), then aria-label (2D), then the host-language label (2E). It never concatenates the sources. — [W3C accname 1.2, WD 4 Nov 2026](https://www.w3.org/TR/accname-1.2/)
- HTML-AAM order for text inputs and textarea: 1) aria-label / aria-labelledby via accname, 2) associated `<label>`(s), concatenated in DOM order, 3) `title`, 4) `placeholder`, 5) `aria-placeholder`, else no name. Fieldset: aria-label/labelledby, then the first `legend` child, then `title`. Other controls: aria-*, then label, then title. — [HTML-AAM §4.1.1, 4.1.5, 4.1.7](https://www.w3.org/TR/html-aam-1.0/)
- When those are empty, content.js uses `nearbyQuestion` (content.js:78-89) BEFORE title/placeholder (content.js:103-104). It walks up to 6 ancestors that hold only this control and returns their text minus controls (`containerText`, content.js:72-76). That text can be a helper line ("e.g. 5"), an error ("This field is required"), a character counter, or a section heading when the section has a single field. All of these then outrank the page's own placeholder or title.
- accname step 2C says a control embedded in a label contributes only its current value. content.js `textOf(label)` takes the label's whole `innerText` (content.js:12, 93). For `<label>Country <select>…</select></label>` this probably includes option text. I did not test this in a browser.
- Radio and checkbox group question: a fieldset legend, then a radiogroup label, then the text of the smallest common ancestor minus the option labels (3 levels), and finally **`first.name`** (content.js:137-160). ARIA checkboxes (`role=checkbox`, used by Google Forms) are registered ONE PER OPTION with the option text as their "label". No group question is attached (content.js:261-264).
- Naukri's chat question finder (`naukriQuestion`, content.js:114-125) runs only for textarea/contenteditable. Naukri radio questions do not get it.
- `isRequired` = `required` / `aria-required` / a trailing `*` on the concatenated label (content.js:132-134). A merged label can end in another field's `*`.

**Options (extension)**
- `visibleOptions` uses the list named in aria-controls/aria-owns. Without one it takes EVERY visible `[role=option]`, `[role=listbox] li`, `ul[class*=option] li` or `[class*=menu] [class*=option]` on the page (content.js:394-400). A dropdown left open, or a nav menu, can supply another field's options. The same global list is used when clicking the choice (content.js:441-449).
- `readDropdownOptions` waits 6 × 120 ms and keeps the first 80 visible rows (content.js:419-430). Virtualised lists only expose rendered rows. The earlier Micron case ("India" chosen as "British Indian Ocean Territory" because the real row was outside the read part) is recorded at applicant.py:161-166.
- Custom comboboxes are skipped if `el.closest("[data-jf-id]")` (content.js:270). `closest()` includes the element itself, and `data-jf-id` is never cleared. So once registered, a custom combobox is never collected again in that page's lifetime. A refill after a validation error, or "replace" mode, silently skips it. This is my reading of the code; I did not run it.
- The AI prompt cuts options to 60 (`f["options"][:60]`, applicant.py:613), and the runner's planner to 25 (plan.py:160). For a 250-row "Phone country code" select (LinkedIn fixture: tests/fixtures/linkedin_easy_apply_structure.json `step1_fields`), the right row can be cut from the list the model sees. The model's free-text reply is then fuzzy-matched (difflib 0.72) against the FULL list (applicant.py:170-174), which can land on a neighbour.

**Field scope**
- The "not an application page" guard covers only `indeed.com/(jobs|q-)` and similar listing URLs (content.js:649). Indeed's job view page with its search bar gets filled.

**Real log evidence** (masked aggregate of autofill_audit.jsonl; no URL, project data)
- 597 answers: 382 by the AI, 215 from the profile/bank. 150 answers had a label of ≤2 words with no "?". 127 AI answers were on labels of ≤3 words.
- Naukri: 23 radio questions arrived labelled `radio-button` (the `name` fallback, content.js:159). The AI "filled" every one (18-21 Nov plus 23 Nov). It answered without ever seeing the question.
- in.indeed.com: the job-search boxes `What` (4) and `Where` (4) were collected and filled by the AI.
- Google Forms: 21 fields labelled `Other response`, the free-text box under a choice question's "Other". The question itself was not attached. 5 were filled; typing there usually selects "Other" in Google Forms (UI behaviour, not verified here). Skill checkboxes (Java, C++, HTML…) arrived as 15 separate checkbox fields with no group question and were answered one by one. Two `Date` fields carried only the sub-label.
- Labels repeated inside one request: 45 answers (From/To (MMM-YYYY), Degree, Specialization, University…). Repeated education/work blocks reach the model with no block index or section.
- 7 labels held 2+ question marks (merged questions), 7 held a greeting ("thank you for…"), 11 held helper/error text.

**Runner (snap.py) uses a DIFFERENT label algorithm**
- snap.py's `labelOf` puts the Workday formField label first, then aria-label, THEN aria-labelledby, then `<label for>`, a wrapping label, previous siblings, legend/nearby labels, placeholder, geometry (nearest short text above/left) and test-id attributes. The first non-empty value wins (snap.py:53-109). So the runner orders aria-label before labelledby, against accname, and the extension concatenates. The same DOM can produce two different questions in the two engines.
- snap.py `groupLabel` accepts any direct child `span`/`p`/`div > label` of 5 ancestors as the group question (snap.py:110-119). That can be an option's own text or a helper line.

### Inferences
- Cause class A, **no accname, no label-quality signal**: label sources are merged or ordered differently from the spec, and heuristic text outranks spec signals. Every downstream rule (bank regexes, `_direct_answer`, prompts) then trusts a string whose origin is unknown.
- Cause class B, **the group/section context is dropped**: radios fall back to `name`, ARIA checkboxes become one field per option, the "Other" box is detached from its choice, and repeated blocks have no index. The model answers sub-labels (Date, From, Degree, Other response, What/Where) as if they were whole questions.
- Cause class C, **incomplete or borrowed options**: global option scraping, an 80-row read and 60/25-row prompt cuts mean the model often chooses from a list that is not the field's full list. Symptoms not yet seen by the owner but expected: a country or college picked from a neighbouring dropdown; a "Notice period" dropdown answered with a "Years of experience" option; refills that never touch custom dropdowns.
- Cause class D, **page scope**: search and filter boxes on job-view pages are treated as application fields.

### Gaps
- The DOM fixtures in tests/fixtures/ are hand summaries (field label/type/count), not DOM snapshots. I could not replay content.js against real ATS markup to measure label errors per site.
- I did not confirm in a browser whether Chrome's `label.innerText` includes `<select>` option text.

## Q2. Where answers go wrong after the question is (mis)read: matching, batching, abstention, overrides, two engines

### Takeaway
Answers come from up to five rule tables and prompts with different, sometimes contradictory policies. "First regex match on a substring" decides many standard fields. The AI's `needs_review` abstention exists, but two later layers deliberately throw it away: the extension's `__jfForceFill` and the runner planner's "never leave required empty / never ask" defaults. Both fill question-blind guesses. The extension and the runner have drifted into separate answer engines.

### Cited Findings
**Rule tables (deterministic answers)**
- Order in the extension: exact saved custom answer → `_job_answer` (role/company) → `bank_answer` → `_direct_answer` (`_profile_rules`) → AI (applicant.py:757-784). `bank_answer` returns the first rule whose regex `search`es the label (answerbank.py:379-404). Many rules are unanchored, so they fire on words anywhere in the label: `e-?mail` (answerbank.py:240), `\b(phone|mobile|contact number|cell|whatsapp|telephone)\b` (245; only alternate/emergency/parent labels that START with those words are excluded, 244), `linked ?in` (246), `\b(first|given|fore) ?name\b` (233).
  - Expected wrong fills on text boxes: "Reference's phone number", "Reporting manager's email" or "Father's first name" get the owner's own value. A source question whose label lists "LinkedIn" gets the LinkedIn URL. For choice fields this is partly saved, because a value that matches no option falls through to the AI (applicant.py:776-777).
- `_profile_rules` (applicant.py:211-253) is a second, overlapping regex table with its own wording. `__jfForceFill` has a third set of regexes (content.js:552, 595-602).
- The extension's custom answers match only on an exact normalised label (applicant.py:765), so a reworded question misses a saved answer.

**AI request shape**
- Output schema: `{id, value: string, needs_review: bool}`. `value` is free text with no enum of options and no evidence field (applicant.py:325-344). Options are written inline as " / "-joined text (applicant.py:612-613), and the reply is mapped back by fuzzy matching (`_clean` → `match_option`, applicant.py:644-652).
- Batching: short fields go 12 per call on gpt-oss-20b at low effort, with the profile and 900 characters of JD but NO resume. Essays go 4 per call with the resume and JD. All calls run in parallel on different keys (applicant.py:574-588, 617-636). Questions like "Years of experience with Docker?" or "Do you know Kubernetes?" are therefore answered without the resume. A conditional pair ("If yes, specify") can land in different calls.
- The prompt mixes "never guess / return '' with needs_review" (applicant.py:394-396) with "present him at his best… answer optional fields too" (386-391) and blanket "obvious facts" (375-378).
- `_sanity` only rejects length mismatches (applicant.py:717-726). The extension rejects an email/phone in an essay box (content.js:700-704). Nothing checks that the answer's KIND fits the question's intent (a city in a "years" box, a yes/no in a name box).

**Abstention is overridden**
- In auto-apply, every "fill" runs `__jobFinderFill(false)` and then immediately `__jfForceFill()` (background.js:469-473): "never stop for a question: whatever the AI left blank is answered best-effort". ForceFill runs again on every repeated forward click, up to 8 times (background.js:495-502).
- ForceFill's labels come from `aria-label || label || legend || closest("div").parentElement.innerText` (content.js:561-563). That container text often holds neighbouring questions, and a negative-word regex (`NEG`, content.js:552) on it decides Yes/No.
- ForceFill values (content.js:586-640):
  - any `type=date` gets **today's date** (586-587), including date of birth or graduation date;
  - every textarea or long box gets one canned sentence (590-591);
  - numeric boxes cycle "0","1","2","3", then "NA","1","0","Yes" until the validator stops complaining (594-605);
  - a select with no "Yes" match gets **`opts[0]`** (621-622);
  - a radio group with no "Yes" gets **`g[0]`** (636).
  On non-LinkedIn pages its root is the whole document (553), and the input selector does not exclude `type=search`.
- Simplify, a commercial tool, shows the same failure: a November 2026 hands-on review found its resume parsing "prefilled date of birth with the current date". — [hirepilot.co Simplify review](https://hirepilot.co/simplify-extension-review-does-it-actually-work/)
- Naukri playbook: in a recruiter-question drawer, click the first option starting with yes/interested/i am/i have/available, whatever the question asks (autoapply.py:1104-1107). "Are you serving a notice period?" or "Do you have a bond?" would get Yes.
- Runner planner policy: "for a required field never leave it empty… The application must be completed and submitted" and "choose the closest equivalent row; if none is close, 'Other'" (plan.py:46-48). DEFAULTS: "never use ask for these… never ask the owner… a required free-text with no fact = a short honest line" (plan.py:179-185). It also contradicts itself: "For ANY current… salary field enter 1 (never 0, never blank)" (plan.py:142) against "current CTC 0… if the page refuses 0 use 1" (plan.py:184). The runner's `match_option` falls back to "the row sharing the most words (never 'no match' for a required dropdown)" (answers.py:66-79).

**Two engines have drifted**
- Option matchers: extension `applicant.match_option` has a `_too_loose` guard (applicant.py:161-174). The runner's `answers.match_option` has none, but adds a negation check and the word-overlap fallback (answers.py:22-80). `choose.pick` is a third matcher with an all-words rule (CLAUDE.md, choose.py). content.js `chooseComboOption` uses whole-word containment both ways (content.js:435-444). Native selects need an exact text match (content.js:483-486).
  - Example: the runner's `alias_match` can map "India" to a row containing the alias word "indian" (answerbank.py:25, 97-102). The extension blocks that row through `_too_loose`, the runner does not.
- Answer banks: the runner copy has rules the extension copy lacks, added 24 Nov: salary currency → "Indian Rupee", "desired annual/monthly gross", salary amount, start date = today + 14 days (github_reader/applybot/answerbank.py:298-303 against fresherpilot/apply/answerbank.py:297). Prompts differ (AUTOFILL_RULES applicant.py:346-410 against plan._CORE plan.py:27-54 and answers.AI_SYSTEM answers.py:~130-146).
- Plan cache: a page signature (host + field kind/label + move buttons) stores "what worked", meaning literal answers and the button that moved on. An entry is dropped only when the replay "does not move the page" (plancache.py:5-11, 80-83, 146). A wrong answer that a portal accepts is replayed on every later job on that portal, and so is a wrong entry choice (Q3).

**Web: how other tools do it, and what users report**
- Fillo (open source) maps fields to profile "slots" with label adapters plus autocomplete/ID heuristics. It can "skip or pause when confidence is low", and the user can "review every fill before it lands in the page". A memory "remembers the values you approved or corrected". The README does not say how confidence is computed. — [CoolSpring8/fillo](https://github.com/CoolSpring8/fillo)
- avid-autofill (open source) changed its unreadable Workday dropdowns from "silently skipped" to a "Needs your answer" list with save-to-question-bank. Relatives and prior-employment questions default to No but go under "Needs review". — [avid-autofill PR #28](https://github.com/athervvidhate/avid-autofill/pull/28)
- Simplify, hands-on retest (Nov 2026), Greenhouse 5/14 required fields filled and LinkedIn Easy Apply 0/6. "How did you hear about us?" was guessed wrong on all three Lever/Workday forms. A US work-authorisation answer was reused for a Taiwan role. It ticked consent/terms boxes and added an education start year not in the resume. — [hirepilot.co](https://hirepilot.co/simplify-extension-review-does-it-actually-work/)
- Vendor-reported accuracy by ATS: about 90% Greenhouse, 85% Lever, 70% Workday, 50% iCIMS, 40% Taleo. These are unattributed tests on competitor sites, so treat them with caution. — [wobo.ai Simplify review](https://www.wobo.ai/blog/simplify-review/), [search summary incl. pitchhired.com](https://pitchhired.com/blog/simplify-vs-jobright)
- LazyApply on Trustpilot scores about 2.3-2.5/5. Users report wrong answers in sensitive fields (salary expectations, visa sponsorship) and incorrect or omitted details. Much of the critical commentary comes from competitors. — [Trustpilot lazyapply.com](https://ca.trustpilot.com/review/lazyapply.com?page=3), [jobwizard.ai](https://jobwizard.ai/blog/lazyapply-review-what-goes-wrong-when-a-bot-submits)
- I found no primary documentation of Simplify, Jobright, Teal or Huntr internals: field detection, label computation, answer mapping.

### Inferences
- Cause class E, **substring-regex intent detection with first-match-wins**: the label decides the intent, a word anywhere triggers a rule, and the rule order is the only tie-breaker. No negative context is checked (whose phone? which section?).
- Cause class F, **free-text answers mapped back by fuzzy matching**: the model never picks an option id, so a truncated list plus difflib plus aliases can choose a near neighbour. Field ids are positional `jf1…` and the model can swap them inside a batch of 12. Nothing checks that the answer's kind fits the field.
- Cause class G, **a completion-over-correctness policy**: ForceFill, the Naukri yes rule and the planner's "never ask" defaults deliberately turn every unknown into a guess. This is the most direct cause of "fills randomly": the system is told to guess, and the guesses are question-blind (`opts[0]`, `g[0]`, today's date, the first of 0/1/2/3).
- Cause class H, **two engines and five rule sources**: the same question gets different answers depending on which pipeline sees it. The repo copy step (CLAUDE.md: copy files to the reader repo) already lets the banks diverge.
- Cause class I, **lock-in through caching**: "page moved on" is treated as proof of correctness.

### Gaps
- No ground-truth labels for the 597 logged answers, so I cannot report an accuracy rate. The audit log keeps no label source and no option list, so I could not tell how many AI answers came from a cut-off list.

## Q3. Page-choice decisions ("Autofill with resume" vs "Apply manually", "Use my last application", "Apply with LinkedIn")

### Takeaway
Entry choice is decided by regex vocabulary, button order and "newly appeared first" rules in the runner, or by an AI prompt that never states a goal for this choice. On a page classified "form"/"unknown", the planner AI decides with no entry policy, and it is told to fill every field and move on, which favours "Apply manually". The plan cache then replays whatever moved the page.

### Cited Findings
- The runner's job-detail rule picks candidates whose text matches `APPLY_WORDS`, an anchored list: apply / apply manually / autofill with (my) resume / use my last application / apply with (linkedin|resume) / quick apply… (classify.py:18-19). It falls back to any `\bapply\b` button. Sorting is (1) buttons that just appeared, then (2) a fixed order list: autofill with resume, use my last application, apply manually, apply now… (engine.py:641-653).
  - Wordings outside the list ("Upload resume", "Import from resume", "Autofill from CV", "Use resume to autofill") never become candidates. "Apply manually" still matches `\bapply\b` and so wins.
  - The "new first" key outranks the order list, so a manual button that renders later than the autofill button is taken first.
- `classify` returns `job_detail` only when there are fewer than 2 application fields and no file/textarea/radio (classify.py:92-93). An entry dialog over a page with a resume file input or search boxes becomes "form"/"unknown" and goes to the AI planner (engine.py:612-614).
- The planner prompt has no entry-choice rule. It says "as a careful, efficient human would" and "Fill EVERY empty required field… END THE SAME PLAN with the click that moves on" (plan.py:28, 37-38). Button text is the only description the AI gets: up to 40 buttons, 50 characters each (plan.py:163-164). Its BLOCKED list removes any button containing "linkedin", "google" or "apple" (plan.py:196). Code comments confirm "Apply Manually" was taken on Workday (engine.py:1259-1260, CBA Nov 19).
- Extension path: NAV_PROMPT lists forward buttons and "never click" words but has no entry policy (autoapply.py:959-981). It runs on gpt-oss-20b at low effort (autoapply.py:1311-1312). `NEVER_CLICK` holds unanchored substrings such as `share`, `message`, `follow`, `block`, `register` (autoapply.py:988-993). This is a word list, not a ranking; e.g. "Register your interest", "Share your resume" or a "Blockchain" job's button would be refused.
- The plan cache keys pages on their move buttons and stores the click that moved on (plancache.py:5-9, 80-83, 146). The first job's entry choice, right or wrong, is replayed on that portal afterwards.

### Inferences
- Cause class J, **entry choice as vocabulary plus order, not goal ranking**: the decision depends on exact wording, render timing and the classifier's page kind. The AI that sometimes decides is optimising "fill fields and move on", not "fastest path that keeps data correct".
- Related symptoms not yet seen: skipping "Use my last application" on a portal where the account exists; choosing "Apply with LinkedIn/Indeed" (blocked in the runner, allowed in the extension) and landing on a social login; picking "Create account" when "Continue as guest" exists; choosing "Save as draft" on a two-button page whose primary button text is unusual.

### Gaps
- No captured DOM of the Workday entry dialog in tests/fixtures/, so I could not replay the CBA/NCR choice.

## Q4. Standards and libraries: accessible name computation

### Takeaway
Use the W3C accname algorithm through an existing implementation rather than hand-written heuristics. dom-accessibility-api runs in real browsers and passes most of the web-platform tests. Keep the custom heuristics only as a lower-confidence fallback, and label them as such.

### Cited Findings
- accname 1.2 (Working Draft, 4 Nov 2026) step order: 2A hidden (aria-hidden counts; `opacity:0` does not), 2B aria-labelledby (referenced nodes concatenated), 2C embedded control (a textbox inside a label contributes its value, a combobox/listbox its chosen option), 2D aria-label, 2E host-language label, 2F name from content, 2I tooltip (title) last. — [W3C accname 1.2](https://www.w3.org/TR/accname-1.2/)
- HTML-AAM: text input/textarea order aria-* → label(s) → title → placeholder → aria-placeholder. Fieldset: aria-* → first legend → title. — [W3C HTML-AAM](https://www.w3.org/TR/html-aam-1.0/)
- dom-accessibility-api provides `computeAccessibleName` / `computeAccessibleDescription`. In Chrome it passes 153/159 accname web-platform tests (jsdom 138/159). Known gap: an inherited visibility context that reappears. Browser support goes back to Chrome 49. — [eps1lon/dom-accessibility-api](https://github.com/eps1lon/dom-accessibility-api)
- Playwright recommends user-facing locators, with `getByRole()` (by accessible name) first, then `getByText`, `getByLabel`, `getByPlaceholder`, `getByAltText`, `getByTitle`, and test ids last. It says role locators follow the W3C ARIA and accname specs. — [Playwright locators](https://playwright.dev/docs/locators)
- Workday DOM: use `data-automation-id` / `data-uxi-*` and ignore dynamic `wd-` ids (cited in the earlier note). — [Nexthink docs](https://docs.nexthink.com/platform/user-guide/adopt/guide-creation-and-management-from-nexthink-applications/configuring-adoption-settings/use-case-element-selectors-for-workday)

### Inferences
- Bundle dom-accessibility-api into content.js and into snap.py's injected script. The extension and the runner then compute the SAME question string from the same DOM, which removes part of cause class H at the source.
- A browser-native alternative is Chrome's own accessibility tree over CDP. The runner already uses Playwright; the extension would need the `debugger` permission and its warning bar. I did not verify the CDP or ariaSnapshot APIs in this session.

### Gaps
- The Playwright docs page I read does not describe `getByLabel`'s exact matching rules or `ariaSnapshot` output. I did not fetch the aria-snapshots page.

## Q5. Prompting form answers without hallucination

### Takeaway
Strict schemas guarantee valid shape, not truth. Recent evidence suggests open-weight models, which this project runs (gpt-oss on Groq, Nemotron on NVIDIA), mostly ignore an "insufficient evidence" escape value. So abstention must be decided by code: question quality, an evidence key that points to a profile fact, and complete option lists. The model should not be trusted to abstain.

### Cited Findings
- Groq strict `json_schema` mode (gpt-oss-20b/120b, qwen3.8-27b) "uses constrained decoding to guarantee that the output will always match your schema exactly". All properties must be required, with `additionalProperties:false`, optional values as `["string","null"]`, and `enum` and `anyOf` supported. The docs also say "Structured outputs are designed to output schema compliance but not semantic accuracy" and advise telling the model how to handle empty or unrelated input, "because it may otherwise hallucinate". — [Groq structured outputs](https://console.groq.com/docs/structured-outputs)
- PhantomFill (arXiv 2607.20492, single author, preprint, v2 27 Jul 2026): with an unanswerable input, required JSON fields pushed fabrication to 100% in 10 of 13 models. GPT-5.5 invented an answer in every JSON trial but said "no data" 98% of the time in free text. The tested fix adds an escape value to every field: enums get `insufficient_evidence`, and strings/arrays become nullable. It "rescues only the frontier": "All nine open models fabricate anyway, at 60 to 100%". Under grammar-constrained decoding, five open models still fabricated 100% and emitted the escape token 0 times on the fields that carried the fabrication. It was used only where escaping cost nothing. Not independently replicated. — [arXiv abs](https://arxiv.org/abs/2607.20492), [arXiv HTML](https://arxiv.org/html/2607.20492)
- Practitioner guidance agrees on making absence legal (nullable or anyOf null) and enforcing the schema rather than suggesting it. These are informal or anecdotal sources. — [OpenAI community thread](https://community.openai.com/t/hallucinations-in-structured-output-when-the-source-data-is-light/959196), [andrew.ooo guide](https://andrew.ooo/answers/how-to-stop-llm-hallucinated-fields-in-structured-data-extraction-2026-guide/)

### Inferences
- The current schema (`value: string`, `needs_review: bool`, applicant.py:325-344) is exactly the "required free field" shape that PhantomFill finds open models fill with fabrications. Adding `needs_review` is not enough on gpt-oss/Nemotron.
- Practical shape per field: `{fid, intent: enum[closed list + "other"], option: enum[option ids of THIS field + "none"] | null, text: string|null, evidence: enum[profile fact keys + "resume" + "none"]}`.
  - Code abstains when evidence is `none` on a factual intent, when the question confidence is low, or when the option list was incomplete.
  - Essays keep free text, but must cite evidence (resume or project key).
- One field per enum means a per-request dynamic schema; Groq strict mode supports per-call schemas. Keep batches small and same-section, so section context and conditional pairs travel together.

### Gaps
- I found no study specific to job-application forms. PhantomFill uses sentiment/theme extraction fields.

## Fix design (synthesis; recommendations, not tested)

1. **One question object (FieldSpec), built the same way in both engines.**
   - Fields: `{fid, frame, kind, question, q_source, q_conf, group:{legend|section_heading, repeat_index k/N}, sub_label (Date/From/Other), required, options:[{oid,text}], options_complete, constraints:{maxlength, pattern, min, max, inputmode, format_hint}, value, error, depends_on}`.
   - `question` comes from accname (dom-accessibility-api), with group/legend joined for radio, checkbox and "Other" boxes.
   - `q_source` ranks the trust: labelledby / aria-label / label / legend = high; title / placeholder = medium; nearby text / geometry = low; `name` / id / test-id = **none**.
   - `fid` is the stamped `data-fp` / `data-jf-id`, with a structural fallback (frame + label + index in group), and is cleared at each collect.
   - One shared JS file is injected by both content.js and snap.py, so the two engines cannot drift on discovery.
2. **Question-quality gate before any answer.** `q_conf = none` means never fill: the field is reported as "question not readable", not sent to the AI. This would have stopped the 23 `radio-button` answers and the Indeed What/Where fills. Page-scope filter: drop inputs inside `header`/`nav`/`[role=search]`/`form[role=search]`, inputs of type search, and inputs outside the application container or dialog.
3. **One answer engine, one table.**
   - Merge `_profile_rules`, both `answerbank.py` copies, ForceFill's regexes and plan.py DEFAULTS into a single intent table: an ordered list of (intent, positive pattern, negative-context pattern such as reference/emergency/manager/father/"how did you hear", answer function, allowed owner default).
   - Intent detection: rules first. Otherwise the AI classifies into the closed intent enum ("other" allowed), and its answer is computed by code from the profile.
   - Publish this engine as one module copied byte-for-byte to the reader repo, with a parity test that fails CI when they differ.
   - One `match_option` with the strictest guards: whole words, negation, `_too_loose`, ambiguity means no pick (as in choose.py).
4. **Choices by option id, not text.** The model returns an option id from the field's own enum, and the list must be complete: scroll virtualised lists, or type-to-search with choose.py's query ladder until the row appears. Options must come from the field's own listbox (aria-controls/owns, or the popup that appeared after opening THIS control, diffed against before). Never use a page-wide `[role=option]` scrape.
5. **Abstention by code** (PhantomFill shows open models will not abstain on their own): evidence key `none` on a factual intent → ask owner; low `q_conf` → ask; incomplete options → ask; legal/consent → owner. Owner-approved defaults (current CTC 1 when 0 is refused, immediate joiner…) live in the intent table as explicit, logged policy. They are never question-blind fallbacks. Remove ForceFill's `opts[0]`, `g[0]`, today's date, canned essay and value cycling. Replace them with a "validation repair" step: read the error text, turn it into a constraint, re-ask the engine for that field only.
6. **Read-back verification for every kind.** After filling, re-read the field through the same FieldSpec reader (value / checked / shown chip / aria-invalid / error). On mismatch, retry with an alternate technique, then mark it orange. Count "filled" only when verified. For Google Forms, check that typing in "Other" did not change the radio.
7. **Section-aware batching.** Batch by group/section, keep conditional pairs together, and give short skill/experience questions the resume (or the skill list).
8. **Entry-choice policy in code.**
   - Classify every entry-like button into a closed enum: `resume_autofill`, `reuse_last_application`, `manual`, `board_quick_apply`, `social_apply` (LinkedIn/Indeed/Google), `guest`, `sign_in`, `create_account`, `save_draft`. Use rules first and an AI classifier with an enum output for unknown wordings, so text order never decides.
   - Rank by the goal "fastest path that keeps data correct": `resume_autofill` (also fills the resume slot; then verify the parsed values against the profile, which the facts guard already does) > `reuse_last_application` (only when a portal account exists, then verify) > `guest` > `manual` > `create_account`/`sign_in` (to their handlers) > `social_apply` (only with a live session) > never `save_draft`.
   - Pass the ranking to the planner prompt as a fixed rule, and refuse a plan that clicks a lower-ranked entry when a higher one is visible (in `check_plan`).
   - Plan cache: store the entry CLASS, not the click. Never cache an entry choice that the policy outranks.
9. **Logging for measurement.** Add `q_source`, `q_conf`, `options_complete`, the option count, intent, evidence key and the verification result to autofill_audit.jsonl and the site memory. Then accuracy by source, site and intent can be measured on real runs. Build real DOM fixtures (saved outerHTML of the LinkedIn, Naukri, Indeed smartapply, Google Forms, Workday and Greenhouse forms) and a test that runs the shared FieldSpec reader on them in headless Chrome.
