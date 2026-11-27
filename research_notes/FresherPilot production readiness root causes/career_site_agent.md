# Why FresherPilot's company-career-site apply runner fills wrong details and picks random dropdown options, and how state-of-the-art web agents avoid it

Scope: a read-only audit of `github_reader/applybot/` (about 6,950 lines in 21 files as of Nov 24 2026), the run logs (`logs/*.txt`, `logs/cba*.log`, `run_lseg.txt`), the run memory (`users/<id>/site_memory/*.json`, 61 career-site files, 712 history steps), an offline probe of the matching functions (pure Python, no browser and no AI), `python -m tests.test_choose` (all passed), and web research. `scripts.test_portals` was NOT run, because it makes real AI calls. No project file was changed. Typed personal values are redacted (`<9ch>` means a 9-character value).

## 1. Root-cause classes (code evidence + run-log evidence)

### Takeaway
The "random option" and "wrong details" symptoms come from about 8 structural causes, not from individual bad cases:
- The code is designed so that a required field must never stay empty ("never be stubborn"), so every layer ends in a fuzzy "best row anyway".
- Options are read as a partial window of the list, and that window is then treated as the whole list.
- There are 9+ different matchers with different rules.
- Success is assumed (no read-back) on several paths, and is explicitly switched off for fallback picks.
- Six decision makers (Workday rules, the answer bank, the AI planner, the AI step, the plan cache, and the "profile corrections" overrides) act on the same field and override each other.
- Values are bound to fields through a flat id list with weak labels and no section context.
- The "fact guard" checks that the words of a value appear somewhere in the profile, not that the value is the right fact for that field.

### Cited Findings

**C1. A "never empty / never stubborn" policy forces guesses, in the prompt and in code**
- The AI prompt orders guessing. plan.py:46-48 says: "NEVER BE STUBBORN about a list value … choose the closest equivalent row; if none is close, 'Other' / 'Not listed'; for a required field never leave it empty … The application must be completed and submitted."
- plan.py:179-185 adds "DEFAULTS (never use ask for these)" and "never leave a required experience field empty and never ask the owner".
- `set_field` was built to guess. Its docstring (engine.py:214-215) says: "if the control will not take it, look at what it really offers and pick the closest row (else Other / Not listed / the first row) and move on."
- engine.py:239-247: when `apply_answer` fails, `js_pick`, then `choose_fallback`, runs and the method returns True ("chose X instead and moved on").
- `js_pick` takes the top-scored row even when nothing fits. actions.py:787: "nothing close -> Other / Not listed, else the best row anyway." actions.py:801-804: with score < 0.5 and no Other row, the top row is kept.
- `match_option` refuses to say "no match". answers.py:66-67 has the comment "(never 'no match' for a required dropdown: the application must still go through)". It falls back to difflib with cutoff 0.72 (answers.py:63-65) and to ≥50% word overlap (answers.py:75-79).
- Live evidence, `logs/allstate_run3.txt` at 347 s, 359 s and 369 s: a question answered `'Yes'` "could not be set (fixed list, picked through the page's own code) … chose **'Pune'** instead and moved on". This happened three times on one page. At 359 s, "the same field was refused 3 times but the page shows no error: pressing the button" followed, and the portal answered with "Errors Found" (363 s).
- Offline probe (the real functions, synthetic option lists):

| Function | Value | Options | Result |
|---|---|---|---|
| `js_pick` scoring | `'Yes'` | a city list | `'Hyderabad'` |
| `js_pick` scoring | `'Karnataka'` | Kerala / Goa / Tamil Nadu | `'Kerala'` |
| `js_pick` scoring | `'Bachelor of Engineering'` | Bachelor of Arts / Master of Engineering / Diploma | `'Master of Engineering'` (score 0.60) |
| `match_option` | `'Male'` | `['Female','Prefer not to say']` (what a partly read list looks like) | `'Female'` |
| `match_option` | `'No'` | `['Not Applicable','Yes']` | `'Not Applicable'` |
| `match_option` | `'Job portal'` | `['LinkedIn','Naukri','Employee Referral']` | `'LinkedIn'` |

**C2. A partial option window is treated as the complete list (the owner's "type the first letters of my country" case)**
- `read_combo_options` (actions.py:270-289) clicks, takes the first non-empty read of visible rows, caps it at 120 and closes. It does not type and does not scroll.
- `visible_options` (actions.py:227-267) keeps only rows on screen within ±480 px of the control (cap 150).
- engine.py:1341-1346 treats a list as "complete" when it has ≤ 25 rows. A value outside that list is refused ("not one of the options").
- `answers.resolve` uses the same ≤ 25 rule (answers.py:188-190).
- The AI never sees more than 25 options per field (plan.py:160).
- Live evidence, `site_memory/Careers_gh_GitLab_8940982002.json`: the Greenhouse "current country of residence" list was read as exactly 8 rows: `['Afghanistan','Albania','Algeria','Andorra','Angola','Antigua and Barbuda','Argentina','Armenia']`. That is the top of a 200+ country list. "India is not one of the options" was then recorded 3 times, and the job took 19 steps.
- Also, search-type lists are never read for the AI at all. The `_wd_multi` loop skips them (engine.py:1286-1287), and only combos that are empty, not multiselect, and among the first 14 get read (engine.py:1283). So the AI writes a wording blind.

**C3. Several matchers that disagree, each with an unsafe last resort**
At least 9 option or field matchers exist:
- `answers.match_option`
- `answerbank.alias_match`
- `actions.best_option`
- `actions.unique_overlap`
- `actions._row_score` (used by `js_pick` and `choose_fallback`)
- `choose.pick` / `same_choice`
- `engine._same_choice` / `_wrong_value` / `_field_shows`
- `workday._degree_option`
- `brain.match_field` and `plan._heal_id`

There are also 8 separate `_norm` functions. Only `choose.pick` refuses ambiguity ("several equal rows = ambiguous = never 'the first'", choose.py:96-128). It is wired into only the Workday multiselect path (actions.py:522-590) and `choose_fallback` (actions.py:922).

The unsafe last resorts:
- `best_option` (actions.py:434-450): a prefix match with no word boundary, then any substring. The probe gives `'India'` → `'Indiana'` and `'IT'` → `'Digital Marketing'` (the "it" in "digital").
- actions.py:625 `_wd_add_one`: `... or (texts[0] if level else None)`. On a second-level (category) list it clicks the FIRST row.
- workday.py:142-152 `_degree_option`: the first option that matches `bachelor`. It returns "Bachelor of Arts" if that row comes before "Bachelor of Engineering".
- Context-free alias groups:
  - answerbank.py:32-33 makes "graduate", "graduation", "undergraduate" and "ug" mean bachelor. The probe gives `match_option('Bachelor of Engineering', ['High School','Graduate',"Master's",'Doctorate'])` → `'Graduate'`, and in US-style lists "Graduate" means postgraduate.
  - answerbank.py:40-41 makes "job portal", "linkedin", "website", "company website", "other" and "social media" all equal.
  - The "india" group includes "indian", so `alias_match('India', ['Indian Ocean','Indonesia'])` → `'Indian Ocean'`.

**C4. Success is assumed, and read-back is switched off exactly where picks are riskiest**
- actions.py:725: for input combos, "a clicked option is the success signal". There is no read-back.
- engine.py:1354: `_wrong_value` is skipped when `_fb_ok` is true. So every fallback pick (C1) is never compared with the wanted value.
- engine.py:1349-1352: the return value of `set_text` is ignored and `sets += 1` happens anyway.
- engine.py:1131-1134 (`do_form`): "with no error message on the page the dropdowns count as answered".
- Read-back confuses the typed filter text with the committed value:
  - snap.py:222 reads `el.value` of an input combobox as its value.
  - `_own_text` (actions.py:377-382) appends input values.
  - `_field_shows` accepts substring containment either way (engine.py:192).
  - So a typeahead where text was typed but no option was committed looks filled.
- engine.py:1550-1551 (`ai_step`) returns "applied" when the AI says done, with no page check. Meanwhile `ai_page` (engine.py:1428-1440) requires the page to confirm. Two paths give two guarantees.

**C5. Rules, the AI, overrides and the cache fight over the same field**
- Dispatch order per form page (engine.py:606-618): Workday program (`workday.step`), then the AI page plan (`plan.ask_ai`), then the rules (`do_form` + `answers.resolve`), then the AI step (`brain.decide`).
- On top of that: the plan cache replay (engine.py:1268-1277) and `_profile_corrections` / `_precheck_before_move` (engine.py:290-397), which rewrite fields right before every Next.
- Live evidence of the fights:
  - `logs/portal_run2.txt` (mock Workday): the source-question fallback list put in 'LinkedIn', while the AI wanted a 10-character wording. `_wrong_value` then refused it ("shows 'LinkedIn' but must be '<10ch>'") 10+ times in 150 s until the page was declared stuck.
  - `logs/ncr_dry1.txt` at 243 s, 340 s and 408 s: "'No' declines what he must accept". The override in engine.py:368-371 kept forcing "I agree" over the AI's 'No'.
- Overrides without section context:
  - engine.py:365 writes `edu[0]["institution"]` (the most recent college) into ANY field labelled school/university/college.
  - engine.py:334-339 maps labels like `^(city|town)` and `^(state|province|region)` to the HOME city/state with no idea which section the field is in. A work-history "City" field would get the home city.
- The plan cache stores what was PLANNED, not what was committed (plancache.py:153-174, `a["value"]`). It counts a page as good when it "clicked and not failed_sets" (engine.py:1457), so a wrong value the portal accepted is replayed for 60 days (`MAX_AGE_S = 60*24*3600`, plancache.py:24).

**C6. Value↔field binding is fragile**
- The AI gets one flat list of ids with labels cut to 90 characters (plan.py:162), no section or entry index, and options cut to 25.
- Labels come from an 8-step fallback cascade in snap.py:53-109: Workday block, aria-label, aria-labelledby, `label[for]`, wrapping label, siblings, ancestor labels, placeholder, geometry ("closest short text above/left"), and data-testid. It is not the browser's accessible name.
- Radio option labels can come out as the QUESTION. `logs/cba_run10.log` 58-98 s shows "could not be set to 'No' (options ['<40ch>', 'Have you previously worked f…'])", 3 times.
- The AI swapped values between adjacent questions. `allstate_run3.txt` 321-381 s: the Yes/No question "Confirm if your skills, experience, & location…" was given a 9-character place-like value 5 times ("not one of the options ['Yes','No']"), while the neighbouring question got 'Yes'.
- The AI invented ids: `allstate_run1.txt` 103 s and `batch5_2.txt` 47 s used `country`, `legal_name`, `email`… as ids, and those actions were dropped.
- `brain.match_field` (brain.py:178-202) binds by containment, so an AI label "Name" lands on the first field containing "name". `plan._heal_id` "lone input takes every answer" (plan.py:239-240).

**C7. The facts guard is a bag-of-words check, not grounding**
- `_in_facts` (plan.py:206-209) passes a value when every word of 3+ letters occurs as a SUBSTRING anywhere in the profile JSON + resume text. It does not check that the value is the right fact for this field. Any college, city or employer in the resume passes for any school/city/employer field.
- The prompt also contains instructions that contradict each other:
  - Salary: "enter 1" (plan.py:142) vs "current CTC 0 … if the page refuses 0 use 1" (plan.py:184).
  - Honesty vs boilerplate: "Facts only: NEVER invent" (plan.py:40) vs a fixed experience sentence (plan.py:182-183).
  - Self-ratings: "present him at his best: give 8" (plan.py:63-69).

**C8. Layered patches and global state**
- 52 dated incident comments (e.g. "Nov 20: …") across the runner: engine.py 24, actions.py 9.
- 150 `except Exception` blocks (actions.py 57, engine.py 36), most of which silently continue.
- Module-level mutable globals carry state between fields: `LAST_COMBO`, `PICKED_FALLBACK`, `CTX_REQUIRED`, `_DEADLINE`, `LEDGER` (actions.py:292, 504-519).
- Log totals over 80 run logs:

| Event | Count |
|---|---|
| "not pressing the button" | 123 |
| "shows X but must be Y" / wrong row | 68 |
| "picked … instead and moved on" fallbacks | 31 |
| profile-correction overrides | 30 |

- Memory totals over 712 steps:

| Step | Count | Share |
|---|---|---|
| "AI plan: 0 fields set, 0 ticked" | 190 | 27% of all steps |
| "(I did not press Save and Continue…)" | 82 | |
| "(my plan was refused before the click)" | 38 | |

### Inferences
- C1 + C2 + C3 together produce the owner's symptom exactly: a partial list is read (C2), the AI's value is missing from it, a lenient matcher or fallback picks the closest-looking row (C3/C1), and nothing checks it (C4). Each patch fixed one example (Indonesia for India, Finland for "Citizen", Bhavnagar college…) but left the policy that a guess is better than an empty field.
- The "AI plan: 0 fields set" rate (27% of steps) suggests the planner often plans against ids or values that the executor or validators then refuse. That is turn-level churn caused by C5/C6, not by model quality.

### Gaps
- Not measured: how often a WRONG value was actually SUBMITTED (portals don't echo answers back). The logs show attempts and fallbacks, not final committed values. A review-page capture before Submit would measure it.
- `scripts.test_portals` (mock portals) was not run because it calls real AI. Its pass/fail on the C2 case (long virtualized list) is unknown from this audit.

## 2. The "human dropdown protocol" as an algorithm, and whether the code implements it end to end

### Takeaway
The owner's protocol maps cleanly onto the WAI-ARIA combobox model (expanded state, listbox, selected option, separate name and value). The code has pieces of it (open-then-read, the search ladder in `choose.queries_for`, ambiguity refusal in `choose.pick`, chip read-back in `_wd_choose_one`), but only the Workday multiselect path chains them together. All other paths skip "classify the list", treat a partial read as complete, pick fuzzily, and verify weakly or not at all.

### Cited Findings
- The ARIA model distinguishes "select-only" comboboxes (like `<select>`, with optional type-ahead to a value "that starts with the typed characters") from editable comboboxes whose typing filters the popup. The popup is linked by `aria-controls`, the highlighted row by `aria-activedescendant`, and the chosen row has `aria-selected=true`. The combobox has "an accessible name that is distinct from [its] value". — [WAI-ARIA APG combobox](https://www.w3.org/WAI/ARIA/apg/patterns/combobox/)
- Keyboard contract: Down Arrow opens the popup and moves into it, Enter accepts the highlighted suggestion, Escape dismisses it. — [WAI-ARIA APG combobox](https://www.w3.org/WAI/ARIA/apg/patterns/combobox/)
- Agent-E's "change observation" watches attributes such as `aria-expanded` with a MutationObserver after each action, and tells the LLM that "a menu has appeared where you may need to make further selection". — [Agent-E, arXiv 2407.13032](https://arxiv.org/html/2407.13032v1)

The protocol, written as an algorithm (P0-P8). Code status per step is in brackets.

- **P0. Identify the control.** Use its role, accessible name (question) and section/entry index, and the popup it controls (`aria-controls`). [Partial: snap.py builds a cascade label; no `aria-controls` linkage; section only via the Workday `block`.]
- **P1. Resolve the wanted FACT before touching the page.** Use the typed profile key plus canonical forms (ISO country name, state, degree level). An unknown fact goes to ask, never to a guess. [Missing: the value comes from the AI or bank text; the prompt forbids asking (C1).]
- **P2. Open the popup and wait for it.** Wait for `aria-expanded=true`, or for a listbox that appeared after the click (scoped by `aria-controls`, else the nearest new listbox). [Partial: `close_open_lists` + geometry grouping (actions.py:210-263); `js_pick` reads document-wide rows (actions.py:775-776), which is how 'Pune' was picked.]
- **P3. Read the rows AND judge completeness.** The list is complete only for a native `<select>`, a listbox whose scrollHeight ≤ clientHeight, or one with `aria-setsize` equal to the rows read. Otherwise mark it partial. [Wrong: count ≤ 25 means complete (engine.py:1342).]
- **P4. Classify the list type** from the question + rows: country, state/province, city, school, degree level, field of study, yes/no, numeric range (years, notice), source ("how did you hear"), EEO, free-taxonomy (skills). [Missing: only regexes on the question text inside individual functions.]
- **P5. If partial or long, search.** Type a type-specific query (country: the canonical name's first 3-4 letters; school: distinctive words; numeric: the number), then re-read the filtered rows. A select-only list gets type-ahead letters plus a read of `aria-activedescendant`. [Partial: `choose.queries_for` ladder exists but only for the Workday multiselect; `pick_in_scrolling_list` scrolls but compares exact text only (actions.py:295-362).]
- **P6. Pick by meaning, with refusal.** In order: exact canonical, a typed alias table (per list type, not global), all-words containment with fewest extra words. A tie means refine the query; no fit means an Other row only if the question allows it and the field is required; else ask. Never "the first" or "the best anyway". [Only in `choose.pick`; the other 8 matchers break this.]
- **P7. Commit and verify.** Click the row (or Down/Enter on the active descendant), then READ BACK the committed value: a `<select>` `selectedOptions`, the combobox's displayed value or chip, `aria-selected` on the row, with the typed filter text excluded. It must `same_choice` the picked row; else undo and go back to P5 with the next query. [Only `_wd_choose_one` (actions.py:576-586) and `pick_in_scrolling_list`; skipped for fallbacks (engine.py:1354).]
- **P8. Record** (field key, list type, query → rows → pick → read-back) in the ledger, and show the AI only a failure summary. [Partial: `choose.Ledger` exists, but it is a module global and keyed without the section.]

### Inferences
- The fix is not new heuristics but one control-agnostic `choose_option(control, fact)` pipeline (P0-P8) that every path must use: native select, ARIA combobox, Workday prompt/multiselect, react-select, radio group.
- A list type should select a strategy table (canonical source + query rule + alias set). For example, country uses an ISO 3166 list for canonical names and aliases. That replaces the global alias groups that cause the "Graduate" = bachelor and "Indian Ocean" = India errors.

### Gaps
- No source documents how Workday's virtualized `promptOption` lists expose `aria-setsize`/`aria-posinset`. The completeness test (P3) must be checked on live captures.

## 3. How browser-use, Skyvern, Stagehand, Agent-E, computer-use agents and job-apply repos handle comboboxes, typeahead, virtualized lists and verification

### Takeaway
The public frameworks converge on "list the real options first, then select by EXACT returned text" for native and ARIA lists, plus "type, wait, pick the best text match" for autocompletes. None of them documents ambiguity refusal or per-field read-back. Verification guidance is generic ("check after each step"). Job-apply bots with looser matching report the same field-mapping failures FresherPilot shows. So FresherPilot cannot copy a solved component and must own P3-P7 itself.

### Cited Findings
- **browser-use:** it exposes two tools, `get_dropdown_options` and `select_dropdown_option`. — [browser-use docs: available tools](https://docs.browser-use.com/customize/tools/available)
  - A test in a browser-use fork asserts that the options output tells the agent to pass the exact text to `select_dropdown_option` (ARIA menus are covered). — [browser-use fork test](https://glama.ai/mcp/servers/@dsouza-anush/browser-use-heroku/blob/430d35aa1e00a656b3bcf1f2292d05e41a40f657/tests/ci/test_aria_menu_dropdown.py)
  - An unofficial tutorial says the select tool targets native selects, styled div dropdowns (Ant/MUI) need click-based handling, and failures come from text that isn't exactly in the list. — [The Neural Base tutorial](https://theneuralbase.com/browser-use/learn/intermediate/dropdown-selection/) (unofficial)
- **Skyvern:**
  - Its `fill_autocomplete` clears the field, types the value character by character, waits (default 1.5 s) for `[role="option"]` / `.pac-item` rows, "picks the best text-similarity match, and clicks it". It returns the typed value if no dropdown appeared. — [Skyvern forms docs](https://www.skyvern.com/docs/sdk-reference/browser-automation/forms.md)
  - Custom listbox buttons and multiselects are found by injected platform-specific JS. — [Skyvern forms docs](https://www.skyvern.com/docs/sdk-reference/browser-automation/forms.md)
  - `validate_mapping` is an LLM check of the field→value mapping against instructions. No widget read-back is documented. — [Skyvern forms docs](https://www.skyvern.com/docs/sdk-reference/browser-automation/forms.md)
  - `select_option` accepts a natural-language prompt ("Select 'United States' from the country dropdown"). — [Skyvern select-option docs](https://www.skyvern.com/docs/sdk-reference/browser-automation/select-option.md)
  - The repo lists a dedicated "Dynamic Auto-complete Agent". — [Skyvern GitHub](https://github.com/Skyvern-AI/Skyvern)
- **Stagehand:**
  - `act()` takes plain-English instructions, including selecting from a dropdown. — [Stagehand act docs](https://docs.stagehand.dev/v4/basics/act)
  - v4 names the action `selectOptionFromDropdown`. — [Stagehand act docs](https://docs.stagehand.dev/v4/basics/act)
  - `observe()` previews candidate actions, and passing an observed Action to `act()` replays its selector directly. — [Stagehand act docs](https://docs.stagehand.dev/v4/basics/act); [Stagehand observe docs](https://docs.stagehand.dev/basics/observe)
  - A third-party mirror says `act()` opens the menu and then selects. That is not confirmed in the official docs. — [Mintlify mirror](https://www.mintlify.com/browserbase/stagehand/methods/act)
- **Agent-E:**
  - Primitive skills are click, enter text, get DOM, open URL and press keys. — [Agent-E](https://arxiv.org/html/2407.13032v1)
  - Three DOM views: text_only, input_fields, all_fields. — [Agent-E](https://arxiv.org/html/2407.13032v1)
  - Every action reports the observed change (MutationObserver plus `aria-expanded`). — [Agent-E](https://arxiv.org/html/2407.13032v1)
  - It calls complex widgets such as date selectors hard for agents, and logs an "oblivious" failure where the date was silently reset by a wrong format. — [Agent-E](https://arxiv.org/html/2407.13032v1)
  - It reports 73.1% on WebVoyager overall. Oblivious failures were 12.8% of tasks, and form-heavy sites were worst (Booking 27.3%, Google Flights 35.7%). — [Agent-E](https://arxiv.org/html/2407.13032v1)
- **Anthropic computer use:**
  - The docs say: "Some UI elements (such as dropdowns and scrollbars) might be tricky for Claude to manipulate using mouse movements … try prompting the model to use keyboard shortcuts." — [Claude computer use tool docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool)
  - They also note that "Claude sometimes acts as if its actions succeeded without explicitly checking their results" and recommend: after each step, check the outcome and only move on once the step is confirmed. — [Claude computer use tool docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool)
- **Playwright:** ARIA snapshots (`page.ariaSnapshot()` / `locator.ariaSnapshot()`) give a YAML accessibility tree with role, accessible name and states such as checked, expanded and selected. — [Playwright ARIA snapshots](https://playwright.dev/docs/aria-snapshots)
- **AIHawk (a LinkedIn auto-applier):** its issue tracker lists "Incorrect Option Selection" (#485), "Ethnicity is being put down instead of State in applications" (#484) and "Bot not following answers … provided in the config file" (#506). These are the same field-mapping and option-choice failure classes. — [ecosyste.ms issue index for AIHawk](https://issues.ecosyste.ms/hosts/GitHub/repositories/feder-cr%2FAuto_Jobs_Applier_AIHawk/issues)

### Inferences
- Skyvern's "best text-similarity match" has the same flaw as FresherPilot's `best_option` / `js_pick`: similarity without refusal picks Kerala for Karnataka. FresherPilot's own `choose.pick` (ambiguity refusal + all-words rule) is stricter than what the public frameworks document, so it should become the only matcher.
- The common pattern worth copying is "options first, then exact text" (browser-use) plus "observe then replay" (Stagehand). The plan cache should store the committed row text and the query that found it, not the AI's intended wording.

### Gaps
- OpenAI Operator/CUA and WebVoyager's own agent were not researched in depth. No source on their combobox handling was retrieved.
- browser-use's source (`tools/service.py`) could not be fetched (HTTP 503/404), so its internal matching (exact vs fuzzy) and whether it verifies are unconfirmed beyond the docs and test above.
- No public Workday-specific auto-apply issue about wrong country picks was found.

## 4. What research says about grounding, accessibility tree vs DOM, and verify-after-act

### Takeaway
Research suggests three things:
- Reducing and aligning the observation (accessibility-tree style, task-relevant elements only) raises success sharply.
- Grounding the model's intent onto the right element is a major, contested bottleneck.
- Silent ("oblivious") wrong actions are a big share of failures. That argues for verifying in code after each act, rather than trusting the model's own verdict.

### Cited Findings
- WebArena: the accessibility tree is "a subset of the DOM tree with elements that are relevant and useful" and more compact than the DOM. — [WebArena, arXiv 2307.13854](https://arxiv.org/pdf/2307.13854)
- AgentOccam: aligning the observation and action space alone (no examples, no extra agents, no search) raised WebArena success by 26.6 points (+161%) over a similar plain agent. — [AgentOccam, arXiv 2410.13825](https://arxiv.org/html/2410.13825v2)
- FocusAgent: keeping only the relevant accessibility-tree lines cut observation size by more than 50% while matching strong baselines. — [FocusAgent, arXiv 2510.03204](https://arxiv.org/html/2510.03204v1)
- SeeAct (Mind2Web): the best grounding strategy still trails oracle grounding by 20-25%, and grounding (turning a textual plan into precise page actions) "remains a major challenge". — [SeeAct, arXiv 2401.01614](https://arxiv.org/html/2401.01614v1)
- Contradicting that: Shlomov et al. find planning is the main bottleneck and that grounding alone reaches near-perfect element accuracy. — [From Grounding to Planning, arXiv 2409.01927](https://arxiv.org/html/2409.01927v1)
- Form-filling benchmarks are hard:
  - FormFactory: zero-shot multimodal LLMs stayed under 5% field-level accuracy. — [FormFactory, arXiv 2506.01520](https://arxiv.org/html/2506.01520v1)
  - FormGym: baseline vision-language agents scored under 1% in most cases, mainly because they could not localize fields. GUI agents scored 10.6-68.0%. — [FormGym, arXiv 2506.14079](https://arxiv.org/html/2506.14079v2)
- Agent-E's failure split (14.1% self-aware vs 12.8% oblivious) and its change-observation feedback point the same way: post-action state must be observed and fed back. — [Agent-E](https://arxiv.org/html/2407.13032v1)

### Inferences
- FresherPilot's snapshot is a custom DOM walk with a heuristic label cascade. Switching the observation for fields to the browser's accessibility tree would remove most of C6: Playwright ARIA snapshot or CDP `Accessibility.getFullAXTree`, giving the computed accessible name, role, value, expanded and selected states. Keep `data-fp` stamps only for acting.
- The grounding-vs-planning dispute matters little here. In the logs, wrong binding (C6) and wrong option choice (C1-C3) dominate, and both can be checked by code without a model.

### Gaps
- No paper found that reports dropdown- or combobox-specific accuracy for web agents. FormFactory and FormGym report per-field-type click accuracy but not combobox selection correctness.

## 5. Is the code's complexity itself a cause? What to delete or unify

### Takeaway
Yes. The runner has 6 decision makers per form page, 9+ matchers, 8 normalizers, about 150 swallowed exceptions and 52 dated incident patches. Each new guard is local, so the layers contradict each other (C5) and the safety properties (refuse ambiguity, verify read-back, never guess) hold on one path only. Deleting the competing layers would fix more than adding guards.

### Cited Findings
(Code facts, read this session; see section 1 for line references.)
- Decision makers on a form page:
  - `workday.step`
  - `plan.ask_ai` (`ai_page`)
  - `answers.resolve` (bank + AI in `do_form`)
  - `brain.decide` (`ai_step`)
  - plan-cache replay
  - `_profile_corrections` / `_precheck_before_move` overrides
- Fallbacks after a failed set: `js_pick`, then `choose_fallback`. Each has its own scoring (`_row_score`), separate from `match_option` and `choose.pick`.
- Two AI schemas and prompts with different rules: `plan._CORE` + blocks vs `answers.AI_SYSTEM`, and `brain.decide`. Example: `AI_SYSTEM` says "value must be EXACTLY one of the given options … return '' and needs_review" (answers.py:134-139), while `plan._CORE` says "never leave it empty … closest equivalent row" (plan.py:46-48).
- Cross-field state lives in module globals (actions.py:292, 504-519). `act.LEDGER` is reset per Run (engine.py:80), but it is keyed by question + value without the section/block (actions.py:528).

### Inferences
Recommended deletions and unifications:
1. Delete `js_pick`, `_row_score`, `best_option`'s substring fallback, `unique_overlap`, the `texts[0]` category click (actions.py:625), `_degree_option`'s first-hit, and `match_option`'s difflib and overlap tails. Replace them with one `choose.pick` (+ per-list-type aliases).
2. One option pipeline (`choose_option`, section 2) used by `apply_answer` for every select, combo, radio and multiselect.
3. One AI contract. The model returns field→fact-key bindings (or "ask"), not free values for factual fields. Delete `brain.decide`'s "fill" path, or route it through the same validator. Remove "done → applied" in `ai_step`.
4. Turn `_profile_corrections` into a pre-submit diff report (expected vs shown, per section) that blocks Submit, instead of silently re-typing values with home-city / first-college assumptions.
5. The plan cache records committed read-back values and the query that found them, and invalidates itself when a later review page shows a mismatch.
6. Replace silent `except Exception: pass` in actions with typed outcomes (`Committed`, `NotFound`, `Ambiguous`, `Partial`, `VerifyFailed`) that the engine and the AI history see.

### Gaps
- No metric of how much behaviour the mock-portal suite covers per path, so the risk of each deletion is unquantified. Run `scripts.test_portals` before and after.

## 6. How to ground facts so no value is invented

### Takeaway
Ground on field→fact BINDINGS, not on value words. Every factual field is filled from a typed profile key resolved by code. The AI only maps question → key (with confidence) or writes clearly marked free-text essays. Unknown facts go to ask the owner, and the answer is saved as a new typed fact.

### Cited Findings
- Today's guard is word-substring presence in the whole profile + resume (plan.py:206-209), and the prompt overrides it with "never ask" defaults (plan.py:179-185). See section 1, C7.
- Skyvern separates mapping (field→value, LLM-validated with `validate_mapping`) from filling (`fill_from_mapping`). — [Skyvern forms docs](https://www.skyvern.com/docs/sdk-reference/browser-automation/forms.md)
- The AIHawk issue "Bot not following answers (specific values) provided in the config file" shows what happens when configured facts are not enforced at fill time. — [AIHawk issues](https://issues.ecosyste.ms/hosts/GitHub/repositories/feder-cr%2FAuto_Jobs_Applier_AIHawk/issues)

### Inferences
1. **Typed profile schema with canonical forms.**
   - `personal.country` = ISO name + alpha-2, `personal.state` = canonical state name, and `education[k]` / `experience[k]` = objects with `level` (enum: secondary, higher_secondary, bachelor, master), `institution`, `field`, `start` / `end` as YYYY-MM.
   - Separate fields for `preferences.*` (cities he would work in) and `policy.*` (owner rules: salary-when-zero = 1, self-rating defaults, source = "Company website").
   - Each policy value is an explicit, owner-approved key, so "invent" vs "policy" is visible.
2. **Binding step.** For each field `{section, entry_index, question, kind, options/list_type}`, the answer bank or the AI returns `{fact_key | policy_key | essay | ask, confidence}`. Code resolves the key to a value, then to a canonical form for the list type, then hands it to `choose_option`.
   - The AI is never allowed to output a factual value directly.
   - Essays are the only free text, checked for invented employers/dates by entity extraction against the profile.
3. **Section-aware validation.** A school field in education block k must equal `education[k].institution` (or its alias). A city in a work block comes from `experience[k].location`, never `personal.city`. That replaces `_in_facts` and `_IDENT`.
4. **Confidence threshold.** A low-confidence binding on a required field means `ask` (Telegram), and the answer is stored as a new typed fact or policy. An optional field stays empty. Remove "never ask" from the prompt.
5. **Pre-submit ledger.** Before the final Submit, compare every committed read-back against its bound key and refuse on mismatch. That is the one global check, replacing the scattered guards.

### Gaps
- No public source benchmarks "bind to key" against "generate value" for form agents. The recommendation comes from the failure evidence here plus Skyvern's mapping/fill split.

## 7. Concrete architecture recommendations

### Takeaway
Rebuild the form layer as observe (accessibility tree + sections) → bind (fact keys) → act (one control-agnostic chooser with refusal) → verify (read-back + change observation) → report (typed outcomes), with one decision maker per field. Keep the existing good pieces (`choose.py`, the attempt ledger, `_same_job`, the "done only when the page confirms" rule, the per-field time budget).

### Cited Findings
- Aligned, compact observations raise web-agent success substantially (AgentOccam +26.6 points; FocusAgent cut observations by more than 50% with no loss). — [AgentOccam](https://arxiv.org/html/2410.13825v2); [FocusAgent](https://arxiv.org/html/2510.03204v1)
- Change observation after each action (aria-expanded, mutations) is the documented feedback signal in Agent-E. — [Agent-E](https://arxiv.org/html/2407.13032v1)
- ARIA combobox semantics (expanded, controls, activedescendant, selected, name ≠ value) define what to read and verify. — [WAI-ARIA APG combobox](https://www.w3.org/WAI/ARIA/apg/patterns/combobox/)
- Anthropic recommends keyboard input for dropdowns and checking each step's result before moving on. — [Claude computer use tool docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool)

### Inferences (ordered)
1. **Observation.** Per field: accessible name (from the AX tree, via Playwright ARIA snapshot or CDP), role, value, required, invalid, section heading + entry index (from the nearest repeated container / fieldset / Workday formField group), `aria-controls`, and list type (P4). Send the AI a sectioned view ("Education 2 › School"), not a flat id list.
2. **Binding** (section 6) replaces free values. Validation in code: the key exists, the section matches, the type fits.
3. **Chooser** (section 2, P2-P7) with three strategies: native select (`select_option` by exact `value`/label after `choose.pick` on the full `options`), select-only listbox (type-ahead letters + read `aria-activedescendant` + Enter), and editable/search list (query ladder + filtered read + click). One matcher (`choose.pick` + per-list-type alias table). Outcomes: `Committed(text)`, `Ambiguous(rows)`, `NotFound(trail)`, `Partial`, `VerifyFailed(shown)`. Never return success without a read-back.
4. **Verification.** After each act: read back the committed value (excluding the typed filter text), plus a change observation (the field's error text, `aria-invalid`, revealed dependent fields). Before every move: a page-level diff of all committed values against their bindings. Before Submit: a review-page capture compared with the bindings, which also gives the missing "wrong values submitted" metric.
5. **Escalation, not guessing.** Ambiguous or NotFound on a required field: one AI call with the TRAIL and the real filtered rows ("these 6 rows tied; pick one row id or say ask"), then ask the owner. The "Other" row only when the question offers it and the bound fact is truly absent from a complete list.
6. **Cache.** Store per portal + section + question: list type, the successful query and the committed row text. Replay it through the same chooser and verify it. Invalidate the entry on a VerifyFailed.
7. **Regression tests.** Turn each log case into a mock-portal fixture (8-row window of a 200-country list; a Yes/No question next to a city list; a radio group whose label leaks into options; source-question alias conflict; "Graduate" in a US degree list; Male missing from a partly read list). Assert the run asks or picks correctly, never a nearby row.

### Gaps
- The cost and latency of an AX-tree snapshot vs the current JS walk on Workday pages was not measured. CDP `getFullAXTree` on big pages may be slow; scope it to the form container.
- Whether Workday/Taleo/SuccessFactors expose correct ARIA (`aria-controls`, `aria-selected`) on their custom lists is unverified. The DOM-geometry fallback must stay for portals that don't.
