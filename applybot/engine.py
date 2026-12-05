"""The apply loop: look (snapshot) -> classify -> act -> check progress. One job at a time.

Returns (status, detail): applied | needs_you | failed | closed | blocked | skipped.
Nothing personal is ever printed: logs carry page kinds, field LABELS and counts, never the values typed.
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from . import actions as act
from . import brain, choose, cloud, mail, plancache
from .answers import form_only, known_skill, match_option, resolve
from .classify import APPLY_WORDS, CREATE_BTN, FINAL, NEXT, classify
from .snap import locate, snapshot, state_key
from .understand import wait_ready

AVOID = re.compile(r"^(accept( all)?( cookies)?|reject( all)?( cookies)?|cookie|manage (cookies|preferences)|modify cookie|cookies? (settings|preferences)|got it|i understand|allow (all|cookies)|back|previous|cancel|close|discard|save for later|sign ?out|log ?out|help|decline|reject|withdraw|skip|no thanks|not now|dismiss|clear|reset|edit|delete|remove|add another|add (a )?(work|education|experience|language|skill|website)|"
                   r"forgot|learn more|view|download|print|share|menu|search|filter|upload|apply with (linkedin|indeed|google|facebook|apple|seek)|sign in with|continue with (google|linkedin|facebook|apple)|google|linkedin|facebook|apple)\b", re.I)
SOCIAL = re.compile(r"(google|linkedin|facebook|apple|microsoft|github|indeed|seek)\b", re.I)
class Stuck(Exception):
    pass

# portals where the OWNER's own account is used (never create an account there): when logged out the runner asks once on Telegram and waits
PORTAL = re.compile(r"(^|\.)(linkedin\.com|naukri\.com|indeed\.com|internshala\.com|wellfound\.com|foundit\.in)$", re.I)


MAX_STEPS = 70
MAX_SECONDS = 15 * 60


_NOT_RESUME = re.compile(r"cover ?letter|transcript|portfolio|photo|picture|image|avatar|logo|id proof|identity|certificate|marksheet|"
                         r"mark sheet|passport|signature|writing sample|sample|recommendation|reference|salary slip|payslip", re.I)


def file_slot_is_resume(f: dict) -> bool:
    """The resume goes into the resume slot only. An optional cover-letter / transcript / photo slot stays empty
    (Nov 18 dry run: Greenhouse's Cover Letter got the resume too); a REQUIRED unnamed or cover-letter slot still
    gets the resume as the best available file (better than a blocked form)."""
    name = f"{f.get('heading') or ''} {f.get('label') or ''} {f.get('name') or ''}"
    if re.search(r"resume|\bcv\b|curriculum", name, re.I):
        return True
    if _NOT_RESUME.search(name):
        return bool(f.get("required")) and bool(re.search(r"cover ?letter", name, re.I))
    return True  # unnamed slot ("Attach"): the resume


def f_label(fields: dict, i: str) -> str:
    return (fields.get(i) or {}).get('label', 'file')[:40] or 'file'


class Run:
    def __init__(self, ctx, job: dict, profile: dict, accounts: list[str], resume_path: str, dry: bool):
        self.ctx, self.job, self.profile, self.accounts = ctx, job, profile, set(accounts)
        self.resume, self.dry = resume_path, dry
        self.page = ctx.new_page()
        for stale in list(ctx.pages):   # tabs a persistent profile restores (new-tab page, about:blank): closed now that our own tab exists
            try:
                if stale != self.page and not re.match(r"^https?://", stale.url or ""):
                    stale.close()
            except Exception:  # noqa: BLE001
                pass
        self.steps: list[str] = []
        self.created: set[str] = set()      # domains where an account was created in this run
        self.tried_signin: set[str] = set()
        self.clicked_create: set[str] = set()
        self.fill_rounds = 0
        self.clicks: dict[str, int] = {}
        self.t0 = time.time()
        self.email = profile["personal"]["email"]
        self.mem = brain.load(job.get("uid") or job.get("url", "job"))   # what already happened on this portal (survives restarts)
        self._act = ""          # the action just taken, described for the history
        self._prev = ("", "")   # (page description, state key) before that action
        self.ai_steps = 0
        from . import choose as _choose
        _choose.set_facts(profile)   # strings a cut-short answer can be widened to (the full institution name...)
        act.LEDGER = _choose.Ledger()
        from . import trace as _trace
        self.trace = _trace.Recorder(job.get("uid") or job.get("url", "job"), job)   # flight recorder: screen + belief + decisions per step
        # THE LOOP (agent.py, Dec 5 2026): one decider on the browser's own tree for every application page. APPLYBOT_LOOP=0 = the old layers.
        # default ON since Dec 5 2026 (live: Experian, OpenAI, Amadeus submitted by the loop; the old layers got 1 of 16 on Dec 4).
        # APPLYBOT_LOOP=0 brings the old layers back for one run.
        self.loop = os.environ.get("APPLYBOT_LOOP", "1") != "0"
        if self.loop:
            from .agent import Agent
            self.agent = Agent(self)

    # ------------------------------------------------------------------ helpers
    def log(self, msg: str) -> None:
        line = f"{int(time.time() - self.t0):>3}s {msg}"
        self.steps.append(line)
        print("   " + line, flush=True)

    def _real_pages(self) -> list:
        """Open tabs that show a real web page. Chrome's own pages (new-tab page, about:blank, chrome://) are never ours: a persistent profile restores a
        blank new-tab page and the runner used to "switch to the new tab" and start searching Google for the job (Nov 20)."""
        out = []
        for p in self.ctx.pages:
            try:
                if not p.is_closed() and re.match(r"^https?://", p.url or "") and "google.com/_/chrome/newtab" not in p.url:
                    out.append(p)
            except Exception:  # noqa: BLE001
                continue
        return out

    SIDE_DOC = re.compile(r"privacy|legal|terms|cookie|polic(y|ies)|statement|notice|disclaimer|help|faq|\.pdf(\?|$)", re.I)

    def adopt_newest_page(self) -> None:
        pages = self._real_pages()
        if pages and pages[-1] != self.page:
            new = pages[-1]
            # Dec 4 (NTT DATA, Workday Create Account): the click also opened the company's privacy statement in a new tab; the runner moved
            # there and the application was lost. A document tab (privacy / terms / policy / PDF) is closed and the form page stays ours.
            try:
                url, title = new.url or "", new.title() or ""
            except Exception:  # noqa: BLE001
                url, title = new.url or "", ""
            if self.page and not self.page.is_closed() and self.SIDE_DOC.search(url + " " + title):
                self.log(f"a document opened in a new tab ({url[:70]}): closed it, staying on the application")
                try:
                    new.close()
                except Exception:  # noqa: BLE001
                    pass
                return
            self.page = new
            self.log("switched to the new tab")

    COOKIE_NO = re.compile(r"^(dismiss|reject( all)?( non-?essential)?( cookies)?|decline( all)?( cookies)?|deny( all)?|only (necessary|essential)( cookies)?|(necessary|essential) (cookies )?only|continue without accepting|refuse( all)?|no,? thanks)$", re.I)

    COOKIE_YES = re.compile(r"^(accept( all)?( cookies)?|accept and (close|continue)|allow( all)?( cookies)?|agree( and (close|continue))?|i agree|i accept|got it|ok|okay|yes,? i agree)\W*$", re.I)

    def dismiss_cookies(self) -> None:
        """Cookie / consent banners cover the page and freeze applications: ACCEPT them (owner, Nov 20: "just give the permission").
        Only when there is no accept button is a reject / necessary-only button used, so the page is never left blocked."""
        for rx, what in ((self.COOKIE_YES, "accepted"), (self.COOKIE_NO, "closed (no accept button)")):
            try:
                btn = self.page.get_by_role("button", name=rx).first
                if btn.is_visible(timeout=300):
                    btn.click(timeout=2000)
                    self.log(f"cookie banner: {what}")
                    self.page.wait_for_timeout(400)
                    return
            except Exception:  # noqa: BLE001
                continue

    def settle(self, ms: int = 450) -> None:
        self.adopt_newest_page()
        self.dismiss_cookies()
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:  # noqa: BLE001
            pass
        self.page.wait_for_timeout(ms)
        try:
            self.page.wait_for_load_state("networkidle", timeout=1000)   # SPAs (Workday) never go idle: do not pay 4 s per page
        except Exception:  # noqa: BLE001
            pass
        r = wait_ready(self.page, 10000)   # understand the page only after it stopped loading: spinners gone, no DOM change for 0.6 s
        self.busy = r.startswith("timeout")
        if self.busy:
            self.busy_since = getattr(self, "busy_since", 0) or time.time()
            self.log(f"page still busy ({r[8:]}), reading it anyway")
        else:
            self.busy_since = 0

    def ai(self, system: str, user: str, schema: dict):
        return cloud.ai(system, user, schema)

    @staticmethod
    def _words(x: str) -> set[str]:
        return {w[:5] for w in re.findall(r"[a-z0-9]+", str(x).lower()) if len(w) > 1 or w.isdigit()}

    def _read_field(self, f: dict) -> dict | None:
        """The same field, read again. FAST PATH: just this one control (its id is stamped on the element: no 0.3-1 s full snapshot per dropdown; ~15 s saved on a
        Workday page of 20 fields). Falls back to a fresh snapshot (ids change per snapshot: matched by label + block + name) when the element is gone."""
        snap0 = getattr(self, "_cur_snap", None)
        if snap0 is not None and f.get("id") and f.get("kind") in ("combo", "select", "text", "email", "tel", "number"):
            try:
                loc = locate(snap0, f["id"])
                if loc.count() == 1:
                    g = dict(f)
                    if f["kind"] == "select":
                        val = loc.evaluate("e => { const o = e.options[e.selectedIndex]; return o && e.selectedIndex > 0 ? (o.textContent || '').trim() : ''; }") or ""
                    elif f["kind"] == "combo":
                        chips = act.selected_items(loc)
                        val = "; ".join(chips) if chips else act._own_text(loc)
                    else:
                        val = loc.input_value(timeout=1500) or ""
                    val = re.sub(r"\s+", " ", str(val)).strip()
                    if re.match(r"^(select|choose|please|search)", val, re.I):
                        val = ""
                    g["value"] = val
                    return g
            except Exception:  # noqa: BLE001
                pass
        try:
            sn = snapshot(self.page)
        except Exception:  # noqa: BLE001
            return None
        for g in sn["fields"]:
            if g["label"] == f["label"] and (g.get("block") or "") == (f.get("block") or "") and (g.get("name") or "") == (f.get("name") or ""):
                return g
        return None

    def _field_shows(self, f: dict, want: str) -> bool:
        """Does this field now display the wanted value? (apply_answer's own check misses some portals' controls)"""
        g = self._read_field(f)
        if not g:
            return False
        w = re.sub(r"\s+", " ", str(want)).strip().lower()
        if g.get("kind") == "checkbox":
            return bool(g.get("checked")) == (w in ("true", "yes", "1", "checked"))
        val = re.sub(r"\s+", " ", str(g.get("value") or "")).strip().lower()
        return bool(val) and not re.match(r"^(select|choose|please|--)", val) and (w in val or (len(val) > 1 and val in w))

    def _wrong_value(self, f: dict, want: str) -> str:
        """The value the field shows when it is CLEARLY a different answer (State 'Goa' when Karnataka was chosen), else ''. A click that landed on the
        wrong row of a long list used to count as success and the wrong value was submitted."""
        g = self._read_field(f)
        if not g or g.get("kind") not in ("combo", "select"):
            return ""
        val = str(g.get("value") or "").strip()
        if not val or re.match(r"^(select|choose|please|--)", val, re.I):
            return ""
        a, b = self._words(want), self._words(val)
        return "" if (a & b or not a) else val

    _KEEP_OPTIONAL = re.compile(r"gender|sex\b|race|ethnic|veteran|disab|citizen|nationality|relocat|notice|salary|ctc|experience|agree|consent|certify|terms|acknowledge|privacy", re.I)

    @staticmethod
    def _same_choice(have: str, want: str) -> bool:
        a, b = Run._words(have), Run._words(want)
        return bool(a and b and len(a & b) / max(len(b), 1) >= 0.6)

    def set_field(self, snap: dict, f: dict, value: str) -> bool:
        """Set one field: the wanted value once; if the control will not take it, look at what it really offers and take the ONE row that means
        the value (choose.match_option), or the list's Other row for a required field. Never a neighbouring row, never "the first row" (Nov 24
        audit). An optional field that still cannot be set is skipped for good; a required one is reported (the AI is told / the owner asked)."""
        key = (f.get("block") or "") + "|" + f["label"][:60]
        self._cur_snap = snap   # the snapshot this field was read from: _read_field re-reads just the one control through it
        self._fb_ok = False
        act.start_budget()   # this field gets ~40 s in total; the fallbacks below get their own short budget
        skip = self.__dict__.setdefault("_skip_fields", set())
        if key in skip:
            return True   # given up on (optional): counts as handled so nothing loops on it
        ok = False
        try:
            if f["kind"] == "combo" and act._is_search_list(locate(snap, f["id"])):
                held = " ".join(act.selected_items(locate(snap, f["id"]))) or str(f.get("value") or "")
                if held and not self._same_choice(held, value) and not re.search(r"hear about|how did you|source|referr", f["label"], re.I):   # a stored choice that is not the wanted one hides the search results: remove it first
                    if act.clear_multiselect(self.page, locate(snap, f["id"])):
                        self.log(f"'{f['label'][:30]}': removed the stored choice '{held[:40]}' before choosing again")
                        self.page.wait_for_timeout(500)
            ok = bool(act.apply_answer(self.page, snap, f, {"value": value, "source": "ai"}))
            self._fb_ok = self._fb_ok or (ok and act.PICKED_FALLBACK)   # a stand-in row chosen ON PURPOSE is not a wrong click
        except Exception:  # noqa: BLE001
            ok = False
        if not ok and f["kind"] in ("combo", "select"):
            act.start_budget(30)   # the fallbacks get their own clock
            loc = locate(snap, f["id"])
            pick = ""
            if not act._is_search_list(loc):   # a fixed list: the page's own code first (no real mouse: nothing on screen can block it)
                pick = act.js_pick(self.page, loc, value)
                if pick:
                    act.LAST_FALLBACK = "fixed list, picked through the page's own code"
            act.CTX_REQUIRED = bool(f.get("required"))
            pick = pick or act.choose_fallback(self.page, loc, value, hint=str((self.profile.get("personal") or {}).get("country") or ""))
            if pick and self._wrong_value(f, pick):   # read back: the control must now show the row that was chosen
                self.log(f"'{f['label'][:30]}': chose '{pick[:30]}' but the field shows '{self._wrong_value(f, pick)[:30]}': not accepted")
                pick = ""
            if pick:
                self._fb_ok = True
                self._fb_pick = pick
                self.log(f"'{f['label'][:30]}': '{str(value)[:30]}' set as the list's own row '{pick[:40]}' ({act.LAST_FALLBACK})")
                return True
        if not ok and not f.get("required"):
            skip.add(key)
            self.log(f"'{f['label'][:30]}' is optional and would not take a value: skipped for good")
            return True
        return ok

    @staticmethod
    def _fit_phone(snap: dict, f: dict, v: str) -> str:
        """A phone number box on a page that has its OWN country-code control takes the national digits only ("Invalid phone number" loop on NTT DATA, Nov 23:
        the AI kept toggling "+91 98..." / "+9198..."). Without such a control a leading +91 stays."""
        if f["kind"] not in ("tel", "text") or not re.search(r"phone|mobile|contact number|cell", f"{f['label']} {f.get('name', '')}", re.I):
            return v
        digits = re.sub(r"\D", "", str(v))
        if len(digits) < 10:
            return v
        has_code_ctl = any(g is not f and g["kind"] in ("select", "combo") and re.search(r"country|region code|phone code|dial|calling", g["label"], re.I) for g in snap["fields"])
        return digits[-10:] if has_code_ctl else v

    def _trim_optional(self, acts: list[dict], snap: dict) -> list[dict]:
        """Speed + robustness: OPTIONAL dropdowns / long text (Skills, Languages, Websites...) are the slowest fields and the usual reason a page
        will not move. They are skipped by default (the short equality / diversity / consent answers stay); in required-only mode (a stuck page)
        every optional field is skipped."""
        fields = {f["id"]: f for f in snap["fields"]}
        only = getattr(self, "required_only", False)
        keep, skipped = [], []
        for a in acts:
            f = fields.get(a.get("id"))
            if a.get("do") in ("set", "tick") and f and not f.get("required") and not self._KEEP_OPTIONAL.search(f["label"]):
                if only or f["kind"] in ("combo", "textarea"):
                    skipped.append(f["label"][:24])
                    continue
            keep.append(a)
        if skipped:
            self.log("skipped optional fields: " + ", ".join(skipped[:6]))
        return keep

    def _facts_blob(self) -> str:
        """What the candidate HAS done / is (personal, education, experience, links, resume text). Not job_preferences: cities he would work in
        are not places he has worked."""
        # job preferences that are facts ABOUT him (notice period, CTC, relocation, authorization, sponsorship, availability) count too: the guard
        # refused "Immediate" for a notice-period question (Dec 4 audit, CC&L). Preferred cities / work mode stay out (not places he has worked).
        jp = {k: v for k, v in (self.profile.get("job_preferences") or {}).items() if k not in ("preferred_locations", "work_mode")}
        return (json.dumps({k: self.profile.get(k) for k in ("personal", "education", "experience", "links")} | {"job_preferences": jp}, ensure_ascii=False)
                + " " + ", ".join(form_only(self.profile)) + " " + str(self.profile.get("resume_text") or "")).lower()

    def _precheck_before_move(self) -> None:
        """Right before Next / Save / Submit: look at the page AS IT IS NOW (a field that was set earlier in the same plan redraws the form: Workday
        shows the address block only after Country) and overwrite stored values that differ from the candidate's details (a saved portal profile
        carried "Goa" / "Bangalore- 560037" / an invented job location into every later application)."""
        try:
            fresh = snapshot(self.page)
            fixes = self._profile_corrections(fresh, [])
            if not fixes:
                return
            self.log("before moving on, correcting: " + "; ".join(f["why"] for f in fixes)[:200])
            by_id = {f["id"]: f for f in fresh["fields"]}
            for fx in fixes[:8]:
                f = by_id[fx["id"]]
                if f["kind"] in ("text", "email"):
                    act.set_text(self.page, locate(fresh, f["id"]), fx["value"])
                elif fx["value"]:
                    self.set_field(fresh, f, fx["value"])
        except Exception as exc:  # noqa: BLE001 - a failed check never blocks the application
            self.log(f"pre-move check skipped ({str(exc)[:60]})")

    def _prune_unsupported_skills(self) -> None:
        """Workday keeps the application as a draft: a wrong skill chip saved by an earlier attempt ("Company Websites") stays on the form.
        Every selected skill chip that the resume / work history does not support is removed."""
        try:
            chips = self.page.locator("[data-automation-id=multiSelectContainer]").evaluate_all(
                """cs => cs.map((c, ci) => { const b = c.closest('[data-automation-id^=formField]'); const l = b && b.querySelector('label,legend');
                    return { ci, q: (l && l.innerText || '').trim(), items: [...c.querySelectorAll('[data-automation-id=selectedItem]')].map((x) => (x.innerText || '').trim()) }; })""")
        except Exception:  # noqa: BLE001
            return
        for c in chips:
            if not re.search(r"skill", c["q"], re.I):
                continue
            for item in c["items"]:
                if item and not self._skill_chip_ok(item):
                    try:
                        box = self.page.locator("[data-automation-id=multiSelectContainer]").nth(c["ci"])
                        chip = box.locator("[data-automation-id=selectedItem]", has_text=item).first
                        btn = chip.locator("[data-automation-id*=DELETE], [data-automation-id*=delete], [aria-label*=Delete i], [aria-label*=Remove i], button, [role=button]").first
                        if btn.count():
                            act.click(self.page, btn)
                        elif not act.remove_items(box.locator("input").first, [item]):
                            continue
                        self.log(f"removed the skill '{item[:30]}': the resume does not support it")
                        self.page.wait_for_timeout(400)
                    except Exception:  # noqa: BLE001
                        pass

    _IDENT = [  # (label regex, profile key): identity facts that are never ambiguous
        (r"^(city|town)\b(?!.*(birth|origin))", "city"), (r"^(state|province|region)\b(?!.*(birth|origin))", "state"),
        (r"^(postal|zip|pin) ?(code)?\b|^pincode$", "pincode"), (r"^country\b(?!.*(code|birth|origin|phone))", "country"),
        (r"^(first|given) name$", "first_name"), (r"^(last|family|sur) ?name$", "last_name"), (r"^e-?mail( address)?$", "email"),
        (r"^address( line)?( 1)?$|^street( address)?$", "address"),
    ]

    def _profile_corrections(self, snap: dict, acts: list[dict]) -> list[dict]:
        """Fields that already hold a value (a saved portal profile from an earlier run, an autofill) which differs from the candidate's own
        details are overwritten. Text fields must match exactly (a city 'Bangalore- 560037' is wrong), lists by their main words."""
        from . import plan

        taken = {a.get("id") for a in acts if a.get("do") in ("set", "tick")}
        per = self.profile.get("personal") or {}
        out = []
        facts = self._facts_blob()
        for f in snap["fields"]:   # a factual text box that already holds something NOT in his facts (an earlier attempt wrote the job's city): clear it
            cur_v = str(f.get("value") or "").strip()
            applies, want_e = plan.entry_fact(f, self.profile)
            if applies:   # a field of a repeated education / work block: entry k must hold profile entry k's own fact
                if f["id"] not in taken and cur_v and want_e and not self._same_choice(cur_v, want_e):
                    out.append({"do": "set", "id": f["id"], "value": want_e, "why": f"'{cur_v[:30]}' is not entry {int(f.get('entry') or 0) + 1}'s fact"})
                    taken.add(f["id"])
                continue
            if (f["id"] not in taken and f["kind"] == "text" and cur_v and len(cur_v) <= 80 and plan._FACT_LABEL.search(f["label"])
                    and cur_v.lower() not in plan._NEUTRAL and not plan._in_facts(cur_v, facts)):
                repl = str(per.get("city") or "") if f.get("required") and re.search(r"location|city", f["label"], re.I) else ""
                out.append({"do": "set", "id": f["id"], "value": repl, "why": f"'{cur_v[:30]}' is not in his facts"})
                taken.add(f["id"])
        edu = [e for e in (self.profile.get("education") or []) if e.get("institution")]
        for f in snap["fields"]:   # stored DROPDOWN values that are wrong: a school that is not his, a consent answered with the opposite meaning
            cur_v = str(f.get("value") or "").strip()
            if f["kind"] == "combo" and not cur_v:   # a search list keeps its choice outside `value`
                cur_v = " ".join(act.selected_items(locate(snap, f["id"]))).strip()
            if f["id"] in taken or f["kind"] not in ("combo", "select", "radio") or not cur_v:
                continue
            lab = f["label"].lower()
            k_e = int(f.get("entry") or 0)
            if re.search(r"school|university|college|institution", lab) and len(edu) > k_e and not self._same_choice(cur_v, edu[k_e]["institution"]) and not plan._in_facts(cur_v, facts):
                out.append({"do": "set", "id": f["id"], "value": edu[k_e]["institution"], "why": f"school '{cur_v[:30]}' is not his (entry {k_e + 1})"})
                taken.add(f["id"])
            elif re.search(r"agree|agreement|consent|confidential|terms|acknowledg|certif|declar|policy", lab) and act.has_negation(cur_v) and not act.has_negation(lab) \
                    and not re.match(r"\s*(are|do|does|did|have|has|is|will|would|can|could|were|was)\b", lab):   # a yes/no QUESTION about an agreement ("Are you subject to a non-compete agreement?") is answered No, not "I agree"
                out.append({"do": "set", "id": f["id"], "value": "I agree", "why": f"'{cur_v[:30]}' declines what he must accept"})
                taken.add(f["id"])
        for f in snap["fields"]:
            if f["id"] in taken or f["kind"] not in ("text", "email", "combo", "select") or not str(f.get("value") or "").strip():
                continue
            lab = re.sub(r"[\s*:]+$", "", f["label"].strip()).lower()
            lab = re.sub(r"\s*\*$", "", lab)
            if plan.entry_fact(f, self.profile)[0] or re.search(r"experience|employment|work|education|school|reference|emergency", str(f.get("section") or ""), re.I):
                continue   # the candidate's OWN address/city/state only belong to his personal details, not to a work, school or reference block
            key = next((k for rx, k in self._IDENT if re.search(rx, lab)), None)
            want = str(per.get(key) or "").strip() if key else ""
            if not want:
                continue
            cur = str(f["value"]).strip()
            import unicodedata

            def norm(x: str) -> str:   # accents ignored (Workday lists "Karnātaka"), punctuation ignored
                x = "".join(c for c in unicodedata.normalize("NFKD", str(x)) if not unicodedata.combining(c))
                return re.sub(r"[^a-z0-9]+", " ", x.lower()).strip()

            if f["kind"] in ("text", "email") or key in ("city", "state", "country"):
                a_, b_ = norm(cur), norm(want)
                alpha = lambda t: set(re.findall(r"[a-z]+", t))
                # text: exact. Place lists: the same WORDS (digits / codes such as "- 560037" or "(+91)" do not make it another place)
                same = a_ == b_ if (f["kind"] in ("text", "email") or key == "city") else alpha(a_) == alpha(b_)   # a city never carries a pin code
            else:
                same = bool(self._words(want) & self._words(cur))
            if not same:
                out.append({"do": "set", "id": f["id"], "value": want, "why": f"'{cur[:30]}' is not the candidate's {key}"})
        return out

    def _confirm_by_mail(self, res: tuple[str, str]) -> tuple[str, str]:
        """After a real submit: look for the portal's "application received" e-mail (second proof, owner Nov 23). Never changes the status."""
        if res[0] != "applied" or self.dry or not mail.configured() or os.environ.get("APPLYBOT_MAIL_WAIT") != "1":
            return res   # the app looks for the "application received" mail in the BACKGROUND after the job (site_apply._confirm_mail_later): no 90 s wait here
        try:
            from urllib.parse import urlparse

            subj = mail.wait_confirmation(urlparse(self.job.get("url", "")).hostname or "", self.t0, brands=[self.job.get("company", "")], minutes=1.5)
        except Exception:  # noqa: BLE001
            subj = ""
        self.log("confirmation e-mail: " + (f"received ('{subj}')" if subj else "none seen yet"))
        return res[0], res[1] + (f" | confirmation e-mail received: {subj}" if subj else " | no confirmation e-mail seen yet")

    _TRANSIENT = re.compile(r"closed|destroyed|navigat|detached|crash|timeout|net::|frame was", re.I)

    def run(self, resume: bool = False) -> tuple[str, str]:
        res, err = None, ""
        try:
            res = self._run_recovering(resume)
            return res
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
            raise
        finally:
            self.trace.finish(res, self.steps, err)

    def _run_recovering(self, resume: bool = False) -> tuple[str, str]:
        """One application. A portal that closes a tab, redirects mid-click or reloads under us is NOT a failure: re-attach to the open page
        and continue from there (up to 4 times); only when the whole window is gone does the run end (needs_you: you closed it)."""
        recoveries = 0
        while True:
            try:
                return self._confirm_by_mail(self._run(resume))
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)
                if not self._TRANSIENT.search(msg):
                    raise
                live = self._real_pages() or [p for p in self.ctx.pages if not p.is_closed()]
                if not live:
                    return "needs_you", "The Chrome window was closed before the application finished"
                recoveries += 1
                if recoveries > 4 or time.time() - self.t0 > MAX_SECONDS:
                    return "needs_you", f"The page kept changing under the runner ({msg[:80]}): finish it by hand"
                self.page = live[-1]
                self.log(f"recovered from a page error ({msg[:70]}): continuing on {self.page.url[:60]}")
                resume = True   # never re-open the start link: carry on from the page that is open
                try:
                    self.page.wait_for_timeout(1500)
                except Exception:  # noqa: BLE001
                    time.sleep(1.5)

    def _run(self, resume: bool = False) -> tuple[str, str]:
        url = self.job["url"]
        err = ""
        for attempt in ((0, 1, 2) if not resume else ()):
            try:
                self.page.goto(url, wait_until="commit" if attempt else "domcontentloaded", timeout=45000)
                err = ""
                break
            except Exception as e:  # noqa: BLE001
                err = str(e)[:80]
                self.log(f"open attempt {attempt + 1} failed: {err}")
                if "has been closed" in err:   # the tab was replaced under us (session restore, a popup that took over): open a fresh tab, try again
                    try:
                        self.page = self.ctx.new_page()
                        self.log("the tab was closed while opening the job: opened a new tab")
                    except Exception:  # noqa: BLE001
                        pass
                self.page.wait_for_timeout(3000)
        if err:
            return "failed", "Couldn't open the apply link"
        last, same = "", 0
        for step in range(MAX_STEPS if not self.loop else 110):
            if time.time() - self.t0 > MAX_SECONDS:
                return "needs_you", "Took too long, finish it by hand"
            self.settle()
            if step % 4 == 0:
                cloud.alive(self.job["id"])
            snap = snapshot(self.page)
            kind = classify(snap)
            from . import trace as _trace
            snap["aria"] = _trace.aria(self.page)   # the browser's own view of the page: recorder + AI on stuck pages (a flat snapshot loses grouping/state)
            self.trace.step(self.page, snap, kind, self.steps)
            if re.search(r"(^|\.)accounts\.google\.|appleid\.apple\.com|(^|\.)facebook\.com$|(^|\.)login\.microsoftonline\.com$", snap["host"]) and not getattr(self, "_in_google", False):
                # a social-login page outside the Google flow (a timed-out attempt left us there): never fill, never "create an account" on it
                self.log(f"on {snap['host']} outside a sign-in flow: going back to the job")
                try:
                    self.page.goto(self.job["url"], wait_until="domcontentloaded", timeout=45000)
                except Exception:  # noqa: BLE001
                    pass
                continue
            if not snap["fields"] and re.search(r"\b(414|431)\b.{0,40}(too long|too large)|request-?uri too long|request header( or cookie)? too large|http (error )?414",
                                                (snap.get("text") or "")[:1500] + " " + (self.page.title() or ""), re.I):
                # Accenture's Azure B2C login (Nov 27) answered HTTP 414: a redirect loop fed by stale cookies in the runner's saved Chrome profile.
                # Clear that host's cookies ONCE and start again from the job page; a second 414 goes to the owner.
                if getattr(self, "_cleared_414", False):
                    return "needs_you", f"{snap['host']} keeps answering 'request too long' (HTTP 414) even with fresh cookies: open it by hand"
                self._cleared_414 = True
                self.log(f"{snap['host']}: HTTP 414 (request too long): clearing its cookies and starting again")
                try:
                    dom = ".".join(snap["host"].split(".")[-2:])
                    self.page.context.clear_cookies(domain=re.compile(re.escape(dom) + "$"))
                    self.page.goto(self.job["url"], wait_until="domcontentloaded", timeout=45000)
                except Exception:  # noqa: BLE001
                    pass
                continue
            if getattr(self, "_signin_pending", None) and kind not in ("signin", "create_account", "otp", "verify_email") and not snap["errors"] and snap["host"] == self._signin_pending:
                brain.ledger_clear(self._signin_pending, "signin")   # the login worked: it must not count against tomorrow's budget
                self._signin_pending = None
            key = kind + "|" + state_key(snap)
            if not getattr(self, "busy", False) and not self.loop:   # the loop has ONE stall detector of its own (agent.Agent: observe.signature)
                # the KEY includes how much is answered (filled fields, ticked boxes, pressed toggles): a one-page form being filled step by step is
                # progress, not a loop (Dec 4: OpenAI's Ashby form was killed at 68 s right after its Yes got selected)
                answered = sum(1 for f in snap["fields"] if f.get("value") or f.get("checked")) + sum(1 for b in snap["buttons"] if b.get("pressed"))
                sig_now = kind + "|" + snap["host"] + "|" + ",".join(sorted({re.sub(r"[^a-z]", "", f["label"].lower())[:24] for f in snap["fields"]})) + f"|{answered}"
                seen_sigs = self.__dict__.setdefault("_sigs", {})
                rec_sig = seen_sigs.setdefault(sig_now, [time.time(), 0])
                rec_sig[1] += 1
                # the same page structure again and again (rows added, values changing: state_key sees "progress"): ~14 looks or 4 min = no progress
                # Dec 4 audit: killed runs were loops repeating one action for 5-12 min (Zensar 871 s / 48 AI calls): stop after 8 looks / 150 s
                if rec_sig[1] >= 8 or (rec_sig[1] >= 5 and time.time() - rec_sig[0] > 150):
                    try:   # LAYER 4 first: the vision model looks once more before giving up
                        rv = self.vision_rescue(snap, kind, f"the same {kind} page after {rec_sig[1]} looks")
                    except Stuck as e:
                        return "needs_you", f"Stuck: {e}"
                    if rv == "acted":
                        rec_sig[0], rec_sig[1] = time.time(), 0
                        continue
                    return "needs_you", f"No progress: still on the same kind of {kind} page after {rec_sig[1]} looks / {int(time.time() - rec_sig[0])} s"
            same = same + 1 if key == last else 0
            if same == 0:
                self.clicks.clear()   # the page changed: pressing "Save and Continue" on the NEXT page is not "going in circles"
            last = key
            if self._act:   # close the previous step in the history: what did that action lead to?
                moved = key != self._prev[1]
                res = (f"-> {kind}: {snap['title'][:40]}" if moved else "same page") + (" | errors: " + "; ".join(e[:80] for e in snap['errors'][:2]) if snap["errors"] else "")
                self.mem["history"].append({"page": self._prev[0], "action": self._act, "result": res})
                self._act = ""
                rec = getattr(self, "_plan_rec", None)
                if rec:   # the page the plan was made on moved on without errors: remember the plan; a cached plan that did not work is deleted
                    self._plan_rec = None
                    # learned only when the page really went FORWARD (a recognised next page), never when a modal merely closed or the run
                    # landed on an unknown page (Dec 4 DataArt: a failed 'Send' was learned and replayed)
                    if moved and not snap["errors"] and kind not in ("unknown", "job_detail", "closed", "blocked", "captcha"):
                        plancache.learn(rec)
                    elif rec.get("from_cache"):
                        plancache.forget(rec["host"], rec["sig"], rec.get("fam_sig", ""))
                        self.log("the cached plan did not work on this page: deleted, the AI takes over")
            self._prev = (f"{kind} | {snap['title'][:40]}", key)
            self.mem["facts"]["last_page"] = f"{kind} @ {snap['host']}"
            brain.save(self.job.get("uid") or self.job.get("url", "job"), self.mem)
            # a page that is still showing its spinner (Workday's "My Information" took 55 s to draw, Nov 18) has not
            # "stayed the same": give it up to 150 s before the stuck rule applies
            if same and getattr(self, "busy", False) and time.time() - (getattr(self, "busy_since", 0) or time.time()) < 150:
                same = 0
            try:   # the newest page picture, so a stuck window can be looked at without the screen (Nov 18, Cisco)
                shot = os.environ.get("APPLYBOT_SHOT")
                if shot:
                    self.page.screenshot(path=shot, full_page=False, timeout=4000)
            except Exception:  # noqa: BLE001
                pass
            self.log(f"{kind} @ {snap['host']} fields={len(snap['fields'])} buttons={len(snap['buttons'])}" + (f" errors={len(snap['errors'])}" if snap["errors"] else "")
                     + " | b: " + ", ".join(x["text"][:22] + ("(off)" if x["disabled"] else "") for x in snap["buttons"][:9])
                     + (" | f: " + ", ".join(f"{x['kind']}:{x['label'][:24]}" for x in snap["fields"][:5]) if snap["fields"] else "")
                     + (" | ERR: " + " ; ".join(e[:90] for e in snap["errors"][:3]) if snap["errors"] else "")
                     + (" | EMPTY-REQ: " + ", ".join(x["label"][:28] for x in snap["fields"] if x["required"] and not x["value"] and x["kind"] not in ("file", "checkbox"))[:200]
                        if any(x["required"] and not x["value"] and x["kind"] not in ("file", "checkbox") for x in snap["fields"]) else ""))
            if self.loop and kind in ("form", "unknown", "job_detail"):   # no ladder of other deciders: the agent escalates by itself
                try:
                    res = self.handle(kind, snap, same)
                except Stuck as e:
                    return "needs_you", f"Stuck: {e}"
                if res:
                    return self.verify(res)
                continue
            cloud.hard = bool(same >= 1 or snap["errors"] or getattr(self, "_refused", False))   # a page that did not move / a refused plan: the strong model; otherwise the fast one
            if same >= 2 and not getattr(self, "required_only", False):
                self.required_only = True   # last resort before giving up: only COMPULSORY fields (owner, Nov 20); optional ones can be what blocks the page
                self.log("page is stuck: switching to required-fields-only")
            if same >= 2 or (snap["errors"] and same >= 1):   # the same state again: the AI looks at the history and decides
                r = self.ai_step(snap, kind)
                if r == "acted":
                    same = 0
                    continue
                # the text AI gives up on a page it cannot read ("no label / no buttons"): the vision model looks first. Never for what only
                # the owner can do (CAPTCHA, sign-in, a fact he must give): those stop at once.
                if isinstance(r, tuple) and r[0] == "needs_you" and not re.search(r"captcha|verify you are human|sign ?in|password|log ?in|verification code|"
                                                                                 r"only you|fact I don.t have|not in your profile|DRY RUN", r[1], re.I):
                    try:
                        rv = self.vision_rescue(snap, kind, "the text AI could not continue: " + r[1][:200])
                    except Stuck as e:
                        return "needs_you", f"Stuck: {e}"
                    if rv == "acted":
                        same = 0
                        continue
                if r:
                    return r
            if same >= 3:   # LAYER 4: before giving up, the vision model looks at the page (vision.py)
                try:
                    rv = self.vision_rescue(snap, kind, f"nothing changed after {same} tries" + (f"; errors: {snap['errors'][0][:120]}" if snap["errors"] else ""))
                except Stuck as e:
                    return "needs_you", f"Stuck: {e}"
                if rv == "acted":
                    same = 0
                    continue
            if same >= 4:
                return "needs_you", f"Stuck on a {kind} page (nothing changed after 4 tries, the AI had no safe next step)"
            try:
                res = self.handle(kind, snap, same)
            except Stuck as e:
                return "needs_you", f"Stuck: {e}"
            if res:
                return self.verify(res)
        return "needs_you", "Too many steps, finish it by hand"

    def verify(self, res: tuple[str, str]) -> tuple[str, str]:
        """A job-portal 'applied' is only believed when the job page itself shows Applied afterwards (a wrong 'applied' would hide a real backlog job)."""
        if res[0] != "applied" or not res[1].startswith("Submitted") or not PORTAL.search(re.sub(r"^https?://(www\.)?", "", self.job["url"]).split("/")[0]):
            return res
        try:
            vp = self.ctx.new_page()
            vp.goto(self.job["url"], wait_until="domcontentloaded", timeout=40000)
            vp.wait_for_timeout(3500)
            sn = snapshot(vp)
            ok = classify(sn) == "already_applied"
            vp.close()
        except Exception:  # noqa: BLE001
            ok = False
        if ok:
            return "applied", "Submitted and confirmed (the job page shows Applied)"
        return "needs_you", "Pressed submit, but the job page does not show Applied: check it by hand"

    @staticmethod
    def _portal_home(url: str) -> bool:
        """The portal's front page / search page (Workday .../en-US/Careers), not a job or an application."""
        from urllib.parse import urlparse
        parts = [x for x in urlparse(url).path.split("/") if x and not re.fullmatch(r"[a-z]{2}-[A-Za-z]{2}", x)]
        return len(parts) <= 1 and not re.search(r"/(job|jobs|apply|application|requisition)/", urlparse(url).path, re.I)

    def handle(self, kind: str, snap: dict, same: int) -> tuple[str, str] | None:
        if self.loop and kind in ("form", "unknown", "job_detail"):
            if kind == "job_detail":
                self.seen_job = True
                if PORTAL.search(snap["host"]) and not getattr(self, "_left_portal", False):
                    return self.do_job_detail(snap)   # LinkedIn / Naukri / Indeed... job page: Easy Apply goes to the extension, company link is followed
            from . import workday
            if workday.is_workday(snap.get("host", "")):
                r = workday.chooser(self, snap)   # Workday's sign-in chooser: Google once, else e-mail (no AI)
                if r != "no":
                    return r
            return self.agent.turn(snap, kind)
        if kind == "job_detail":
            self.seen_job = True
        elif getattr(self, "seen_job", False) and kind in ("form", "unknown", "job_detail") and self._portal_home(snap["url"])                 and re.search(r"/job/|/apply", self.job.get("url", ""))                 and (snap["fields"] or snap["buttons"]) and not getattr(self, "busy", False) and not (kind == "form" and len([f for f in snap["fields"] if f["label"].strip() or f["kind"] == "file"]) >= 3)                 and not re.search(r"job_application|application_id|/application|apply", snap["url"], re.I):   # a real form (SuccessFactors keeps it on a one-segment URL) is never "closed"
            # Apply on a job page sent us to the portal's home: the posting no longer takes applications (Workday LSEG, Nov 18: the req was a year old).
            # Wandering through the site's search for it burned minutes and never found it.
            return "closed", "The posting no longer accepts applications: the portal sent Apply back to its home page"
        if kind == "submitted":
            from .classify import SUBMITTED
            m = SUBMITTED.search(snap["text"])
            self.log(f"submitted? url={snap['url'].split('?')[0][-70:]} matched='{(snap['text'][max(0, m.start() - 30):m.end() + 30] if m else '')[:110]}' headings={snap['headings'][:2]}")
            return "applied", "Submitted (the page confirms it)"
        if kind == "already_applied":
            # only a clear statement counts as applied; a vague match (or a greyed button we cannot see) is left to the owner, never reported as done
            if re.search(r"you('ve| have) already applied|already applied (for|to) this|already submitted an application", snap["text"], re.I) or any(
                    re.match(r"^(\W*)(applied|already applied|application submitted|view (my )?application)(\W*)$", b["text"], re.I) for b in snap["buttons"]):
                return "applied", "Already applied earlier"
            return "needs_you", "The page may say you already applied; check it by hand (not marked as applied)"
        if kind == "closed":
            return "closed", "The posting is closed or removed"
        if kind in ("captcha", "blocked"):
            if same == 0:
                self.page.wait_for_timeout(7000)   # some checks clear by themselves
                return None
            if kind == "captcha" and not getattr(self, "_captcha_prefilled", False) and len(snap.get("fields") or []) > 1:
                # a FORM with a CAPTCHA box: fill everything the profile answers first (code only, the CAPTCHA box and Submit are never
                # touched), so the owner only solves the CAPTCHA and presses Submit (form lab: the run stopped with the name still empty)
                self._captcha_prefilled = True
                try:
                    from . import workday
                    workday.fill_known(self, snap)
                    return "blocked", "Everything I could fill is filled; solve the CAPTCHA and press Submit in the open window"
                except Exception as exc:  # noqa: BLE001
                    self.log(f"pre-fill before the CAPTCHA failed: {str(exc)[:80]}")
            return "blocked", "Bot check / CAPTCHA: needs you"
        if kind == "account_exists":   # a previous try already created it: use the password we derive for this portal
            self.created.add(snap["host"])
            cloud.account(snap["host"], self.email)
            b = next((x for x in snap["buttons"] if re.match(r"^(sign ?in|log ?in|login|back to (the )?(log ?in|sign ?in)( page)?)$", x["text"], re.I) and not x["disabled"]), None)
            if not b:
                return "needs_you", f"An account for {snap['host']} already exists and I can't find its sign-in button"
            self.press(snap, b)
            return None
        if kind == "otp":
            return self.do_otp(snap)
        if kind == "verify_email":
            return self.do_verify_email(snap)
        if kind == "signin":
            return self.do_signin(snap)
        if kind == "create_account":
            return self.do_create(snap)
        if kind == "job_detail":
            return self.do_job_detail(snap)
        if kind in ("form", "unknown") and os.environ.get("APPLYBOT_WD_AI") != "1":
            from . import workday   # Workday application steps: a program fills what is known (no AI call); the AI only gets what is still open

            r = workday.step(self, snap)
            if r != "ai":
                return r
        if kind in ("form", "unknown") and os.environ.get("APPLYBOT_RULES_ONLY") != "1":   # the AI drives these pages; the rules are the fallback
            r = self.ai_page(snap, kind)
            if r != "unavailable":
                return r
        if kind == "form":
            return self.do_form(snap)
        return self.do_unknown(snap, same)

    def press(self, snap: dict, b: dict) -> None:
        self._act = f"click {b['text'].strip().lower()}"
        """Click a button; the same control (kind + text + link target) pressed 3 times means we are going in circles."""
        key = f"{snap['host']}|{'a' if b['link'] else 'b'}|{b['text'].lower()}|{b.get('href', '')[:80]}"
        self.clicks[key] = self.clicks.get(key, 0) + 1
        if self.clicks[key] > 3:
            raise Stuck(f"pressing '{b['text']}' again and again changes nothing")
        if self.dry and re.match(r"^(submit( (my )?application)?|send( application)?|finish|complete application|confirm( and submit)?)\s*$", b["text"].strip(), re.I):
            # last line of defence for every click path (rules, AI plan, AI step): a dry run NEVER presses the final Submit
            self.log(f"DRY RUN: not pressing '{b['text']}'")
            self.dry_blocked = True
            return
        if re.match(r"^(submit( (my )?application)?|send( application)?|finish|complete application|confirm( and submit)?|apply( now)?)\s*$", b["text"].strip(), re.I) \
                and getattr(self, "seen_job", False) and not self._same_job(snap):
            raise Stuck(f"this page is not the job '{self.job.get('title', '')[:60]}' (it shows another posting): not submitting")
        self.log(f"click '{b['text']}'")
        if re.match(r"^(submit( (my )?application)?|send( application)?|finish|complete application|confirm( and submit)?)\s*$", b["text"].strip(), re.I):
            self._final_pressed = time.time()   # from here on the confirmation check decides, never vision (vision_rescue)
        act.click(self.page, locate(snap, b["id"]))

    # ------------------------------------------------------------------ job page -> application
    EXTERNAL = re.compile(r"(company|employer|external|careers?)\b.*(site|website|page)|apply (externally|on website)|apply on .*(site|website)", re.I)

    def do_job_detail(self, snap: dict) -> tuple[str, str] | None:
        cands = [b for b in snap["buttons"] if APPLY_WORDS.match(b["text"]) and not b["disabled"] and not SOCIAL.search(b["text"])]
        if not cands:
            cands = [b for b in snap["buttons"] if re.search(r"\bapply\b", b["text"], re.I) and not b["disabled"] and not AVOID.match(b["text"])]
        if not cands:
            return "needs_you", "No Apply button found on the job page; buttons: " + ", ".join(x["text"][:20] for x in snap["buttons"][:8])
        from . import entry
        prev = getattr(self, "_prev_buttons", set())
        # The way in is chosen by its CLASS (resume autofill > last application > guest > manual > plain Apply), never by page order or by which
        # button appeared last (Nov 24 audit: "Apply manually" won over "Autofill with resume"). Among equal classes a newly opened menu item first
        # (Wipro: "Apply now" opens a menu with its own "Apply Now").
        cands.sort(key=lambda b: (entry.rank(b["text"]), 0 if (b["link"], b["text"].lower(), b.get("href", "")) not in prev else 1))
        self._prev_buttons = {(x["link"], x["text"].lower(), x.get("href", "")) for x in snap["buttons"]}
        b = cands[0]
        if PORTAL.search(snap["host"]) and not self.EXTERNAL.search(b["text"]) and not getattr(self, "_left_portal", False):
            return "handoff", f"'{b['text']}' is the portal's own Easy Apply: handed to the extension system in your normal Chrome"
        if self.dry and re.match(r"^(submit|send|finish|complete|confirm)", b["text"], re.I):
            return "needs_you", "DRY RUN: stopped before the final Submit"
        self.press(snap, b)
        return None

    # ------------------------------------------------------------------ accounts
    def email_pw(self, host: str) -> tuple[str, str]:
        """(user name or email, password) for a portal: after an account recovery the recovered user name and the new password."""
        pws = cloud.passwords_for(host)
        who = getattr(self, "usernames", {}).get(host) or self.email
        if host in getattr(self, "pw_override", {}):
            return who, self.pw_override[host]
        return who, pws[min(getattr(self, "pw_idx", {}).get(host, 0), len(pws) - 1)]

    def _fill_by_kind(self, snap: dict, mapping: list[tuple[Any, str]]) -> None:
        for f, v in mapping:
            act.set_text(self.page, locate(snap, f["id"]), v)

    def _find_link(self, snap: dict, rx: re.Pattern) -> dict | None:
        for b in snap["buttons"]:
            if rx.search(b["text"]) and not b["disabled"] and not SOCIAL.search(b["text"]):
                return b
        return None

    def wait_for_owner_login(self, snap: dict) -> tuple[str, str] | None:
        """A job portal shows its login page: the owner signs in once in this Chrome window (asked on Telegram); the session is kept for good."""
        host = snap["host"]
        self.log(f"not signed in to {host}: asking the owner once")
        try:
            cloud.otp_request(self.job["id"], "login", f"Sign in to {host} in the Chrome window on your laptop (only the first time).", host)
        except Exception:  # noqa: BLE001
            pass
        end = time.time() + 20 * 60
        while time.time() < end:
            self.page.wait_for_timeout(5000)
            cloud.alive(self.job["id"])
            try:
                sn = snapshot(self.page)
            except Exception:  # noqa: BLE001
                continue
            if classify(sn) not in ("signin", "create_account") or not PORTAL.search(sn["host"]):
                self.log("signed in, continuing")
                return None
        return "needs_you", f"Not signed in to {host}: sign in in the Chrome window and I will retry"

    def do_signin(self, snap: dict) -> tuple[str, str] | None:
        host = snap["host"]
        if PORTAL.search(host):
            return self.wait_for_owner_login(snap)
        if any(re.search(r"resend account verification|verify (your )?(e-?mail|account)|verification (link|e-?mail)", b["text"], re.I) for b in snap["buttons"]) or \
                any(re.search(r"verif|not (yet )?(been )?(activated|confirmed)", e, re.I) for e in snap["errors"]):
            # Workday: right after "Create Account" the sign-in refuses until the mailed link is opened. Read it from Gmail; never treat this as a wrong password.
            self.created.add(host)
            cloud.account(host, self.email)
            self.log("the new account needs its e-mail verified: reading the link from Gmail")
            return self.do_verify_email(snap)
        email, pw = self.email_pw(host)
        if not brain.budget_left(host, "signin") and host not in getattr(self, "pw_override", {}):
            known_acct = (host in self.accounts and host not in self.created) or os.environ.get("APPLYBOT_RECOVER_FIRST") == "1"   # the owner said: reset it (still one reset mail per day)
            if known_acct and not getattr(self, "_recovered", False) and brain.budget_left(host, "reset"):
                # The account exists but its password was refused: the safe way forward is ONE password-reset mail (own budget), not giving up
                # and not another login try (failed logins lock accounts). The reset sets the password we derive for this portal.
                self._recovered = True
                self.log(f"{host}: the saved password was refused: resetting it by e-mail (once)")
                from .recover import recover

                res = recover(self, host, self.t0 - 60)
                if res:
                    return res
                self.tried_signin.discard(host)
                return None
            return "needs_you", f"{host}: today's sign-in budget ({brain.LEDGER_CAPS['signin']}) is used up: not trying again (a failed login can lock the account). Sign in by hand or run again tomorrow."
        if os.environ.get("APPLYBOT_RECOVER_FIRST") == "1" and not getattr(self, "_recovered", False) and host not in getattr(self, "pw_override", {}):
            self._recovered = True   # owner said: the account exists, credentials unknown: reset first (failed sign-ins lock Taleo accounts)
            from .recover import recover

            self.usernames = {**getattr(self, "usernames", {}), host: self.email}   # the owner confirmed user name = email
            res = recover(self, host, self.t0 - 60)
            if res:
                return res
            self.tried_signin.discard(host)
            return None
        known = host in self.accounts or host in self.created
        make = self._find_link(snap, re.compile(r"(create (an )?account|register|sign ?up|new (user|candidate)|don't have an account|join)", re.I))
        if not known and make and host not in self.clicked_create:
            self.clicked_create.add(host)
            self.log("no account here yet: opening 'create account'")
            act.click(self.page, locate(snap, make["id"]))
            return None
        # signed in once already on this page with the same inputs and still here: try the other password, then the create-account link
        if not hasattr(self, "pw_idx"):
            self.pw_idx = {}
        # Email-first sign-in (Amazon, some SuccessFactors / Avature tenants): the first page asks only for the e-mail. That step is NOT a login try:
        # counting it charged the day's budget twice per real login, and marking it "tried" made the password page look like a refused login, so the
        # OTHER password was typed (Nov 27: Amazon, Fujitsu, Barclays all hit "today's sign-in budget is used up" on their first run of the day).
        if not any(f["kind"] == "password" for f in snap["fields"]) and host not in self.tried_signin:
            steps = getattr(self, "_email_steps", {})
            self._email_steps = steps
            if steps.get(host, 0) < 2 and any(f["kind"] in ("email", "text") for f in snap["fields"]):
                steps[host] = steps.get(host, 0) + 1
                for f in snap["fields"]:
                    if f["kind"] in ("email", "text") and not f["value"]:
                        act.set_text(self.page, locate(snap, f["id"]), email)
                self.log("sign-in: e-mail step")
                before = self.page.url
                r = self._press(snap, re.compile(r"^(sign ?in|log ?in|login|continue|next|submit)$", re.I))
                self._wait_signin_result(before, email_step=True)
                return r
        if host in self.tried_signin and self.pw_idx.get(host, 0) == 0 and len(cloud.passwords_for(host)) > 1:
            self.pw_idx[host] = 1
            self.tried_signin.discard(host)
            email, pw = self.email_pw(host)
        if host in self.tried_signin:
            # Taleo & co. offer "Apply as Guest": no account needed (an existing account of ours with unknown credentials is no blocker)
            if (getattr(self, "_guest_used", False) or host in self.created or host in self.accounts) and not getattr(self, "_recovered", False):
                self._recovered = True   # the email has an account whose credentials we do not have: user name + password reset by mail
                from .recover import recover

                res = recover(self, host, self.t0 - 60)
                if res:
                    return res
                self.tried_signin.discard(host)
                return None
            guest = next((b for b in snap["buttons"] if re.match(r"^(apply|continue) as (a )?guest$|^(apply|continue) without (an )?(account|signing in)$|^guest( apply)?$", b["text"], re.I) and not b["disabled"]), None)
            if guest and not getattr(self, "_guest_used", False):
                self._guest_used = True
                self.log("sign-in did not work: applying as a guest")
                self.press(snap, guest)
                return None
            if make and host not in self.clicked_create:
                self.clicked_create.add(host)
                self.log("sign-in did not work: trying 'create account'")
                act.click(self.page, locate(snap, make["id"]))
                return None
            from . import google_login

            if google_login.has_google(snap) and not getattr(self, "_google_tried", False):
                self._google_tried = True
                return google_login.sign_in(self, snap)
            return "needs_you", f"Couldn't sign in to {host} (check the account / password)"
        self.tried_signin.add(host)
        brain.ledger_add(host, "signin")
        self._signin_pending = host
        for f in snap["fields"]:
            if f["kind"] == "password":
                act.set_text(self.page, locate(snap, f["id"]), pw)
            elif f["kind"] in ("email", "text") and not f["value"]:
                act.set_text(self.page, locate(snap, f["id"]), email)
        self.log("signing in")
        before = self.page.url
        r = self._press(snap, re.compile(r"^(sign ?in|log ?in|login|continue|next|submit)$", re.I))
        self._wait_signin_result(before)
        return r

    def _wait_signin_result(self, before_url: str, email_step: bool = False) -> None:
        """After pressing Sign in: WAIT until the page reacts (new address, the password box gone, or an error shown), up to ~15 s. Re-reading the page at once saw
        the same sign-in page, called it a refused password, tried the OTHER password and then a reset (Amazon Jobs, Nov 23: three bad logins in 5 s)."""
        for _ in range(30):
            try:
                self.page.wait_for_timeout(500)
                if self.page.url != before_url:
                    return
                sn = snapshot(self.page)
                has_pw = any(f["kind"] == "password" for f in sn["fields"])
                if sn["errors"] or (has_pw if email_step else not has_pw):   # e-mail step: wait for the password box to APPEAR
                    return
            except Exception:  # noqa: BLE001
                return

    DOC_LINK = re.compile(r"((read|review|view|open)( and)?( accept| agree)?.*(privacy|terms|policy|statement|agreement|conditions|notice))|((accept|agree to|i agree( to)?|i accept).*(privacy|terms|policy|statement|agreement|conditions))", re.I)
    DOC_OK = re.compile(r"^(accept|i accept|accept (all|and continue|terms)|agree|i agree|agree and continue|ok|okay|continue|confirm|done|close|yes)$", re.I)

    def accept_documents(self, snap: dict) -> bool:
        """Portals that make you OPEN the privacy statement / terms and press Accept before the box can be ticked or the form sent."""
        host = snap["host"]
        if getattr(self, "_docs_done", None) is None:
            self._docs_done = set()
        for b in snap["buttons"]:
            if b["disabled"] or not self.DOC_LINK.search(b["text"]) or SOCIAL.search(b["text"]) or f"{host}|{b['text']}" in self._docs_done:
                continue
            self._docs_done.add(f"{host}|{b['text']}")
            self.log(f"opening '{b['text'][:50]}' to accept it")
            home = self.page
            n0 = len(self.ctx.pages)
            act.click(self.page, locate(snap, b["id"]))
            self.page.wait_for_timeout(1500)
            opened = len(self.ctx.pages) > n0
            if opened:
                self.page = (self._real_pages() or [p for p in self.ctx.pages if not p.is_closed()])[-1]
            s2 = snapshot(self.page)
            ok = next((x for x in s2["buttons"] if self.DOC_OK.match(x["text"]) and not x["disabled"]), None)
            if ok:
                self.log(f"pressing '{ok['text']}'")
                act.click(self.page, locate(s2, ok["id"]))
                self.page.wait_for_timeout(1000)
            if opened and not self.page.is_closed() and self.page != home:   # a document opened in its own tab: back to the form
                self.page.close()
            self.page = home
            return True
        return False

    def fix_named_errors(self, snap: dict) -> None:
        """Workday lists "Error-<field> The field <field> is required": the field itself can be invisible to the page reader (a 1px input behind a styled
        control). Find it by its label and fill it from the answer bank / AI, so the form can move on."""
        from .answers import resolve
        done = getattr(self, "_named_done", set())
        self._named_done = done
        for e in snap["errors"]:
            m = re.search(r"Error-?\s*(.+?)\s+The field", e)
            if not m:
                continue
            label = m.group(1).strip(" :*")
            if not label or label in done:
                continue
            if any(label.lower() in f["label"].lower() and f["value"] for f in snap["fields"]):
                continue
            done.add(label)
            try:
                ctl = self.page.get_by_label(re.compile(re.escape(label[:60]), re.I)).first
                if ctl.count() == 0:
                    ctl = self.page.locator(f'[aria-label*="{label[:40]}" i], [data-automation-id*="multiselect" i]').first
                fake = {"id": "named", "kind": "combo", "label": label, "required": True, "value": "", "invalid": False, "error": "", "options": [], "name": "", "placeholder": "", "autocomplete": "", "maxlength": 0}
                ans = resolve([fake], self.profile, self.job, self.ai).get("named")
                if ans and ans["value"]:
                    ok = act.set_combo(self.page, ctl, ans["value"], ans.get("alts"))
                    self.log(f"named-error field '{label[:40]}': {'set' if ok else 'could not set'}")
            except Exception as ex:  # noqa: BLE001
                self.log(f"named-error field '{label[:40]}': {str(ex)[:60]}")

    def repair_invalid(self, snap: dict) -> int:
        """A field the page marks invalid / shows an error for: read the error and set the next sensible value (end month = start + 1,
        salary 0 -> 1, "enter a number" -> 0 / 1 ...). No AI, so it is instant and works on every portal. Max 3 tries per field."""
        from . import repair
        tried = getattr(self, "_repair_tries", {})
        self._repair_tries = tried
        n = 0
        for f in snap["fields"]:
            if f["kind"] in ("file", "radio", "checkbox", "select", "combo") or f.get("disabled") or f.get("readonly"):
                continue
            key = (snap["host"], f.get("block") or f.get("name") or f["label"][:60])
            new = repair.repair_value(f, snap["fields"], tried.get(key, 0))
            if new is None or new == str(f.get("value") or ""):
                continue
            tried[key] = tried.get(key, 0) + 1
            try:
                ok = act.set_text(self.page, locate(snap, f["id"]), new)
            except Exception:  # noqa: BLE001
                ok = False
            self.log(f"repair '{f['label'][:40]}': {f.get('value', '')!r} -> {new!r} ({(f.get('error') or f.get('validation') or 'invalid')[:60]}) {'ok' if ok else 'failed'}")
            n += 1 if ok else 0
        return n

    HEAR = re.compile(r"linkedin|twitter|indeed|glassdoor|referr|friend|conference|job ?board|job portal|campus|career|website|social|search engine|google|blog|event|newspaper|naukri", re.I)
    HEAR_PREF = ["linkedin", "job board", "job portal", "careers website", "career", "company website", "website", "internet", "social", "other"]

    def fill_checkbox_groups(self, snap: dict) -> set[str]:
        """'How did you hear about us' = a group of boxes where ONE must be ticked (each box looks 'required'). Tick the best matching one.
        Returns the ids of all boxes in handled groups so they are not reported as missing."""
        groups: dict[str, list[dict]] = {}
        for f in snap["fields"]:
            if f["kind"] == "checkbox" and f.get("grp"):
                groups.setdefault(f["grp"], []).append(f)
        handled: set[str] = set()
        for boxes in groups.values():
            if len(boxes) < 3:
                continue
            labels = [b["label"] for b in boxes]
            if sum(1 for l in labels if self.HEAR.search(l)) < 3:
                continue
            handled.update(b["id"] for b in boxes)
            if any(b.get("checked") for b in boxes):
                continue
            pick = None
            for pref in self.HEAR_PREF:
                pick = next((b for b in boxes if pref in b["label"].lower()), None)
                if pick:
                    break
            pick = pick or boxes[-1]
            act.set_checkbox(self.page, locate(snap, pick["id"]), True)
            self.log(f"'how did you hear' group: ticked '{pick['label'][:30]}'")
        return handled

    def _resume_listed(self, snap: dict) -> bool:
        """The page already shows our resume file (Taleo lists attached files in a table and refuses a second copy:
        "This file has already been attached", Nov 18)."""
        import os as _os

        name = _os.path.basename(self.resume or "").lower()
        text = (snap.get("full_text") or snap.get("text") or "").lower()
        return bool(name and name in text) or any(re.search(r"already (been )?(attached|uploaded)", e, re.I) for e in snap.get("errors") or [])

    def _file_done(self, f: dict) -> bool:
        """A file box we already uploaded to (the page may re-render it empty, with a new id, once the file is processed)."""
        return f["kind"] == "file" and (f["value"] != "" or (f["label"] or f["name"]).strip().lower() in getattr(self, "_uploaded", set()))

    def untick_marketing(self, snap: dict) -> None:
        from .answers import MARKETING
        for f in snap["fields"]:
            if f["kind"] == "checkbox" and f.get("checked") and MARKETING.search(f["label"]) and not f["required"]:
                act.set_checkbox(self.page, locate(snap, f["id"]), False)

    def do_create(self, snap: dict) -> tuple[str, str] | None:
        host = snap["host"]
        if PORTAL.search(host):
            return self.wait_for_owner_login(snap)
        email, pw = self.email_pw(host)
        pwf = [f for f in snap["fields"] if f["kind"] == "password"]
        for f in pwf:
            act.set_text(self.page, locate(snap, f["id"]), pw)
        others = [f for f in snap["fields"] if f["kind"] != "password"]
        ans = resolve(others, self.profile, self.job, self.ai)
        for f in others:
            a = ans.get(f["id"])
            if a and a["value"]:
                act.apply_answer(self.page, snap, f, a)
        from .answers import CONSENT, MARKETING
        for f in others:   # consent boxes on a sign-up form ("Yes I Consent", "I agree...") are part of creating the account
            if f["kind"] == "checkbox" and not f.get("checked") and (f["required"] or CONSENT.search(f["label"])) and not MARKETING.search(f["label"]):
                act.set_checkbox(self.page, locate(snap, f["id"]), True)
        self.untick_marketing(snap)
        if (any(re.search(r"privacy|terms|agreement|statement|accept", e, re.I) for e in snap["errors"]) or True) and self.accept_documents(snap):
            return None
        self.log("creating the account")
        self.created.add(host)
        r = self._press(snap, re.compile(r"(create|register|sign ?up|join|submit|continue|next)", re.I))
        if not r:
            cloud.account(host, email)
        return r

    def do_otp(self, snap: dict) -> tuple[str, str] | None:
        host = snap["host"]
        code = None
        since = self.t0 - 180
        # The page asks us to REQUEST the code first ("Get OTP", "Send code"): press it once per portal per run (counted in the daily code-mail
        # budget: every press mails the owner), then only a code that arrives after that press is used (an older one is stale).
        from .classify import REQUEST_CODE

        req_btn = next((b for b in snap["buttons"] if not b["disabled"] and REQUEST_CODE.match(b["text"].strip())), None)
        asked = self.__dict__.setdefault("_code_asked", {})
        if req_btn and host not in asked:
            if not brain.budget_left(host, "code_mail"):
                return "needs_you", f"{host}: today's code-mail budget is used up: not asking for another code (each one mails you)"
            # the code box may need the e-mail / phone first (a text box that is not the code box): the answer bank fills it
            from . import workday as _wd

            _wd._generic(self, snap, set())
            self.press(snap, req_btn)
            brain.ledger_add(host, "code_mail")
            asked[host] = time.time()
            self.settle(1500)
            return None   # look at the page again: the code box appears now
        if host in asked:
            since = asked[host] - 5
        got = mail.wait(host, since, "code", 3, [self.job.get("company", "")])   # straight from Gmail: nothing for the owner to do
        if got:
            self.log(f"read the {got[0]} from Gmail")
            code = got[1]
        else:
            req = cloud.otp_request(self.job["id"], "code", "", host)
            self.log("no mail found: asking on Telegram")
            code = cloud.otp_wait(req, self.job["id"])
        if not code:
            return "needs_you", f"{host} wanted a verification code and none arrived in 10 minutes"
        if code.startswith("http"):
            self.page.goto(code, wait_until="domcontentloaded", timeout=40000)
            return None
        boxes = [f for f in snap["fields"] if f["kind"] in ("text", "number", "code", "tel", "password")]
        named = [f for f in boxes if re.search(r"code|otp|passcode|pin", f"{f['label']} {f['name']}", re.I)]
        if named and len(named) < len(boxes):
            boxes = named + [f for f in boxes if f not in named]   # the box that is labelled as the code first (a blank hidden box may come before it)
        split = [f for f in boxes if re.search(r"digit|code", f"{f['label']} {f['name']} {f['placeholder']}", re.I)]
        if len(split) >= 4 and len(code) <= len(split) and not all(f["maxlength"] == 1 for f in split[:4]):
            # one digit per labelled box (Oracle HCM "Enter verification code digit 1..6"): typing the whole code into box 1 needs the page to jump
            for f, ch in zip(split, code):
                act.set_text(self.page, locate(snap, f["id"]), ch)
        elif len(boxes) >= 4 and all(f["maxlength"] == 1 for f in boxes[:4]):
            act.click(self.page, locate(snap, boxes[0]["id"]))
            self.page.keyboard.type(code, delay=80)
        elif boxes:
            act.set_text(self.page, locate(snap, boxes[0]["id"]), code)
        self.log("code entered")
        r = self._press(snap, re.compile(r"(verify|confirm|submit|continue|next|activate|validate)", re.I))
        if r is None and not any(re.search(r"(verify|confirm|submit|continue|next|activate|validate)", b["text"], re.I) for b in snap["buttons"] if not b["disabled"]):
            self.page.keyboard.press("Enter")
        return r

    def do_verify_email(self, snap: dict) -> tuple[str, str] | None:
        host = snap["host"]
        val = None
        got = mail.wait(host, self.t0 - 180, "link", 2, [self.job.get("company", "")])
        if not got:   # the mail may not name the portal: any verification mail of the last 15 minutes, before the owner is bothered on Telegram
            self.log("no portal-named mail yet: looking at any recent verification mail")
            got = mail.wait(host, time.time() - 900, "link", 1.5, [], loose=True)
        if got:
            self.log(f"read the {got[0]} from Gmail")
            val = got[1]
        else:
            req = cloud.otp_request(self.job["id"], "link", "Open the email from this site and send me its verification link", host)
            self.log("no mail found: asking on Telegram")
            val = cloud.otp_wait(req, self.job["id"])
        if not val:
            return "needs_you", f"{host} wants the email verified and nothing arrived in 10 minutes"
        if val.startswith("http"):
            self.page.goto(val, wait_until="domcontentloaded", timeout=40000)
        else:
            self.log("got a code instead of a link: looking for a box")
        # the link verified the account in this browser; the original apply link continues from the portal's own sign-in
        self.page.goto(self.job["url"], wait_until="domcontentloaded", timeout=40000)
        return None

    # ------------------------------------------------------------------ the form
    def do_form(self, snap: dict) -> tuple[str, str] | None:
        # Workday & co. render after the first load: a "form" with no labelled field and no Next/Submit is a page still loading (or a header only)
        real = [f for f in snap["fields"] if (f["label"].strip() and f["label"].strip().lower() not in ("english", "language", "search")) or f["kind"] in ("file", "textarea")]
        action = [b for b in snap["buttons"] if not b["disabled"] and re.match(r"^(next|continue|submit|save|review|apply|send)\b", b["text"], re.I)]
        if not real and not action:
            self.loading = getattr(self, "loading", 0) + 1
            if self.loading <= 6:
                self.log("page still loading, waiting")
                self.page.wait_for_timeout(2000)
                return None
        self.fill_rounds += 1
        self.untick_marketing(snap)
        self.fix_named_errors(snap)
        if self.repair_invalid(snap):
            self.page.wait_for_timeout(400)
        grouped = self.fill_checkbox_groups(snap)
        fields = [f for f in snap["fields"] if f["id"] not in grouped]
        # custom dropdowns: read their options first so the answer is matched to a real option
        for f in fields:
            if f["kind"] == "combo" and not f["value"] and not f["options"] and f["required"]:
                f["options"] = act.read_combo_options(self.page, locate(snap, f["id"]))
        ans = resolve(fields, self.profile, self.job, self.ai)
        done: set[str] = set()
        failed: list[str] = []
        for f in fields:
            a = ans.get(f["id"])
            if not a or not a["value"] or f.get("disabled") or f.get("readonly"):
                continue
            ok = False
            try:
                ok = act.apply_answer(self.page, snap, f, a)
            except Exception:  # noqa: BLE001
                ok = False
            (done.add(f["id"]) if ok else failed.append(f["label"][:50]))
        for f in fields:   # resume
            if f["kind"] == "file" and not f["value"]:
                if self._resume_listed(snap):
                    self.log("resume already attached on this page: not uploading again")
                    continue
                if not file_slot_is_resume(f):
                    self.log(f"file slot left empty: {(f.get('heading') or f['label'])[:40]}")
                    continue
                if act.upload(self.page, locate(snap, f["id"]), self.resume):
                    done.add(f["id"])
                    self._uploaded = getattr(self, "_uploaded", set()) | {(f["label"] or f["name"]).strip().lower()}
                    self.log(f"resume uploaded ({f['label'][:30] or 'file'})")
        self.log(f"filled {len(done)} field(s)" + (f"; couldn't set: {', '.join(failed[:4])}" if failed else "") + (f" [combo: {act.LAST_COMBO}]" if act.LAST_COMBO else ""))
        self.page.wait_for_timeout(500)
        # look again: what is still empty / invalid?
        snap2 = snapshot(self.page)
        missing = []
        for f in snap2["fields"]:
            if f["kind"] in ("password",) or f["id"] in grouped or self._file_done(f):
                continue
            empty = (not f["value"]) if f["kind"] != "checkbox" else not f.get("checked")
            if (f["required"] and empty and f["id"] not in done) or ((f["invalid"] or f["error"]) and f["required"]):
                missing.append(f)
        # fields the page REJECTED (red message / invalid state) are re-answered from what the message says: the spec learns the expected shape,
        # the same answer is re-formatted, and when that gives the identical text the AI is asked with the page's own words (max 2 tries per field)
        tries = getattr(self, "_fix_tries", None)
        if tries is None:
            tries = self._fix_tries = {}
        rejected = [f for f in snap2["fields"] if f["kind"] not in ("password", "file", "checkbox") and (f["error"] or (f["invalid"] and f.get("validation")))
                    and not f.get("disabled") and tries.get(f["id"], 0) < 2]
        if rejected:
            retry = []
            for f in rejected:
                tries[f["id"]] = tries.get(f["id"], 0) + 1
                self.log(f"page rejected '{(f['label'] or f['name'])[:30]}': {(f['error'] or f.get('validation'))[:90]}")
                retry.append(dict(f, invalid=True, error=f["error"] or f.get("validation"), _force_ai=tries[f["id"]] > 1, value=""))
            ans3 = resolve(retry, self.profile, self.job, self.ai)
            for f in retry:
                a = ans3.get(f["id"])
                if a and a["value"] and a["value"].strip().lower() != (next((x["value"] for x in rejected if x["id"] == f["id"]), "") or "").strip().lower():
                    try:
                        act.apply_answer(self.page, snap2, f, a)
                        self.log(f"re-answered '{(f['label'] or f['name'])[:30]}' in the shape the page asked for")
                    except Exception:  # noqa: BLE001
                        pass
            self.page.wait_for_timeout(500)
            snap2 = snapshot(self.page)
            missing = []
            for f in snap2["fields"]:
                empty = (not f["value"]) if f["kind"] != "checkbox" else not f.get("checked")
                if f["kind"] != "password" and f["id"] not in grouped and not self._file_done(f) and ((f["required"] and empty and f["id"] not in done) or ((f["invalid"] or f["error"]) and f["required"])):
                    missing.append(f)
        # the same fields on this page, answered again with the portal's error text (once per page)
        if missing and self.fill_rounds % 2 == 1:
            retry = [f for f in missing if f["kind"] not in ("file",)]
            ans2 = resolve([dict(f, value="", invalid=True) for f in retry], self.profile, self.job, self.ai)
            for f in retry:
                a = ans2.get(f["id"])
                if a and a["value"]:
                    try:
                        act.apply_answer(self.page, snap2, f, a)
                    except Exception:  # noqa: BLE001
                        pass
            self.page.wait_for_timeout(400)
            snap2 = snapshot(self.page)
            missing = [f for f in snap2["fields"] if f["kind"] != "password" and f["id"] not in grouped and not self._file_done(f) and f["required"] and ((not f["value"]) if f["kind"] != "checkbox" else not f.get("checked"))
                       and not (f["id"] in done and f["kind"] in ("combo", "radio"))]
        buttons = [b for b in snap2["buttons"] if not b["disabled"] and not AVOID.match(b["text"]) and not SOCIAL.search(b["text"])]
        final = next((b for b in buttons if FINAL.match(b["text"])), None)
        nxt = next((b for b in buttons if NEXT.match(b["text"])), None)
        target = final or nxt
        if not target:
            target = next((b for b in buttons if b["primary"]), None)
        # Workday shows a chosen dropdown value as a tag / in the label, so "empty?" cannot be read for those: with no error message on the page the
        # dropdowns count as answered, and the portal's own validation (after Save / Continue) tells us if one really is missing.
        if missing and not snap2["errors"]:
            missing = [f for f in missing if f["kind"] not in ("combo", "select")]
        if missing and done and getattr(self, "dyn_rounds", 0) < 4 and len(snap2["fields"]) > len(snap["fields"]):
            # a dynamic form: answering one field (Country...) reveals more required fields. Fill the newly shown ones before giving up.
            self.dyn_rounds = getattr(self, "dyn_rounds", 0) + 1
            self.log("the form grew: filling the newly shown fields")
            self.page.wait_for_timeout(800)
            return None
        self.dyn_rounds = 0
        if missing:
            names = ", ".join(sorted({(f["label"] or f["name"] or f["kind"])[:60] for f in missing})[:6])
            return "needs_you", f"Couldn't answer: {names}"
        if not target:
            self.log("page text: " + re.sub(r"\s+", " ", snap2.get("text", ""))[:400])
            r = self.ai_step(snap2, "form")
            if r == "acted":
                return None
            if r:
                return r
            return "needs_you", "No Next / Submit button found; buttons: " + ", ".join(x["text"][:20] for x in snap2["buttons"][:8])
        if final and FINAL.match(target["text"]) and self.dry:
            return "needs_you", "DRY RUN: everything filled, stopped before the final Submit"
        self.press(snap2, target)
        self.settle(700)
        return None

    # ------------------------------------------------------------------ unknown page
    def _skill_chip_ok(self, item: str) -> bool:
        """A chip in a SKILLS box stays only when it IS one of the candidate's skills (exact, or the skill with a bracket note / generic extra words:
        choose.skill_row). A row merely sharing words with a skill is wrong: "IBM Machine Learning for z/OS" is not Machine Learning (Genpact Dec 5)."""
        if known_skill(self.profile, item):
            return True
        m = re.fullmatch(r"\s*([^()]+?)\s*\(([^()]{2,15})\)\s*", item)   # "Natural Language Processing (NLP)": the name or its short form is his
        if m and (known_skill(self.profile, m.group(1)) or known_skill(self.profile, m.group(2))):
            return True
        sk = self.profile.get("skills")
        mine = ([i for r in (sk.get("rows") or []) for i in r.get("items", [])] + list(sk.get("also_know") or [])) if isinstance(sk, dict) else []
        from .workday import CORE_SKILLS
        for s in mine + form_only(self.profile) + [x for x in CORE_SKILLS if self._supported(x)]:
            if choose.skill_row([item], s):
                return True
        return False

    def _supported(self, label: str) -> bool:
        """A skill / technology box is ticked only when the resume (or work history) really mentions it: the acronym in brackets, else a
        distinctive word of the label. "None of the above" is never ticked."""
        if re.search(r"none of the above|not applicable|^none$", label, re.I):
            return False
        # agreements / certifications / acknowledgements are statements about the candidate's own application, not skills: always tickable
        # (Workday "Yes, I have read and I certify" was refused as "the resume does not support ticking this" and blocked the whole page)
        if re.search(r"\b(i|we)\b.{0,40}\b(agree|certify|acknowledge|consent|accept|understand|confirm|declare|authori[sz]e|have read)\b|\b(terms|privacy|conditions|declaration|consent|certif)", label, re.I):
            return True
        if known_skill(self.profile, label):
            return True
        text = ((self.profile.get("resume_text") or "") + " " + json.dumps(self.profile.get("experience") or []) + " " + str(self.profile.get("job_preferences", {}).get("relevant_experience", ""))).lower()
        if not text.strip():
            return False
        acr = re.search(r"\(([A-Za-z0-9+#.]{2,12})\)", label)
        keys = []
        if acr:
            keys.append(acr.group(1).lower().rstrip("s"))
        keys += [w for w in re.findall(r"[a-z0-9+#.]{5,}", label.lower()) if w not in ("large", "language", "models", "model", "based", "using", "other", "technologies")]
        return any(k and k in text for k in keys)

    def _close_pickers(self, snap: dict) -> None:
        """A month / date picker that is still open covers the buttons below it (Nov 18, Cisco: 'Add experience' sat under the open month picker, the
        click did nothing and the AI repeated the same plan for minutes): click an empty spot at the left margin so the picker closes first."""
        try:
            open_pick = any("picker opened" in (f.get("label") or "").lower() for f in snap.get("fields", [])) or \
                self.page.locator("[class*=datepicker]:visible, [class*=monthpicker]:visible, [class*=calendar]:visible").count() > 0
            if open_pick:
                self.page.mouse.click(12, 420)
                self.page.wait_for_timeout(350)
        except Exception:  # noqa: BLE001
            pass

    def _same_job(self, snap: dict) -> bool:
        """Checked once per run on a page that shows the job; a confirmed job stays confirmed (Dec 4 audit: the guard stopped runs on the sign-up
        and candidate-profile pages that follow the job page, which name no job at all: EZiL, Ascendion, Desirous)."""
        if getattr(self, "_job_ok", False):
            return True
        if classify(snap) in ("signin", "create_account", "otp", "verify_email"):
            return True   # account pages carry no job to compare with
        ok = self._same_job_check(snap)
        if ok:
            self._job_ok = True
        return ok

    def _same_job_check(self, snap: dict) -> bool:
        """False when the page is clearly ANOTHER job (Micron Nov 18: 'Staff Design Engineer, DRAM' instead of 'Engineer, Data Science'; NTT DATA Business
        Solutions Nov 23: the portal showed 'Account Manager (w/m/d)' in Germany instead of the Hyderabad AI/ML role). Reads the WHOLE page (a dialog
        hides the rest from the snapshot text). The requisition number, when the title has one, must appear; otherwise at least 70 % of the title's words."""
        title = str(self.job.get("title") or "").lower()
        # the job's own id from the link it was found with (amazon.jobs/.../10454438/...): the same id in the page's address = the same job, whatever the title says
        job_ids = set(re.findall(r"(?<![0-9])\d{6,}(?![0-9])", str(self.job.get("url") or "")))
        if job_ids and any(i in str(snap.get("url", "")) for i in job_ids):
            return True
        FILLER = ("the", "and", "for", "with", "only", "graduates", "graduate", "fresher", "freshers", "batch", "hiring", "entry", "level", "engineer(s)")
        text = (snap.get("title", "") + " " + snap.get("text", "")).lower()
        try:
            text += " " + (self.page.inner_text("body", timeout=3000) or "")[:30000].lower()
        except Exception:  # noqa: BLE001
            pass
        if job_ids and any(i in text for i in job_ids):
            return True
        # a composite Telegram title ("SDE 1 2026 | Software Dev Engineer I, 2026 Graduates Only") is judged part by part: ONE part that fits is enough
        parts = [p for p in re.split(r"\s[|/\u2013\u2014-]\s|\|", title) if p.strip()] or [title]
        if len(parts) > 1 and any(self._title_fits(p, text, FILLER) for p in parts):
            return True
        words = [w for w in re.findall(r"[a-z0-9+#]{3,}", title) if w not in FILLER]
        if not words or len(text) < 200:
            return True
        ids = [w for w in words if re.fullmatch(r"[a-z]{0,3}\d{4,}", w)]
        if ids and not any(i in text for i in ids):
            return False
        rest = [w for w in words if w not in ids]
        if not rest:
            return True
        return sum(1 for w in rest if w in text) / len(rest) >= (1.0 if len(rest) <= 2 else 0.7)

    @staticmethod
    def _title_fits(part: str, text: str, filler: tuple) -> bool:
        """Does one part of a title fit the page: its requisition number appears, else at least 70 % of its distinctive words (all of them when only one or two)."""
        words = [w for w in re.findall(r"[a-z0-9+#]{3,}", part) if w not in filler]
        if not words:
            return False
        ids = [w for w in words if re.fullmatch(r"[a-z]{0,3}\d{4,}", w)]
        if ids and any(i in text for i in ids):
            return True
        rest = [w for w in words if w not in ids]
        return bool(rest) and sum(1 for w in rest if w in text) / len(rest) >= (1.0 if len(rest) <= 2 else 0.7)

    _HONEST_DROP = ("the resume does not support ticking this", "would be invented")

    def _ask_if_unanswerable(self, snap: dict, acts: list) -> None:
        """A REQUIRED field whose only honest answer is not in the profile / resume (Cigna, Nov 24: 5 required skill boxes the resume does not list):
        retrying cannot help, and ticking them would be lying. Ask the owner at once instead of looping until the 4-minute watchdog."""
        fields = {f["id"]: f for f in snap.get("fields", [])}
        names = [fields[a["id"]]["label"] for a in acts
                 if a.get("do") == "_dropped" and a.get("id") in fields and fields[a["id"]].get("required")
                 and not fields[a["id"]].get("checked") and not str(fields[a["id"]].get("value") or "").strip()
                 and any(r in str(a.get("_drop", "")) for r in self._HONEST_DROP)]
        if names:
            self._unanswerable(snap, names)

    def _unanswerable(self, snap: dict, names: list) -> None:
        names = list(dict.fromkeys(str(n).strip()[:40] for n in names if str(n).strip()))
        self.log(f"required but not true for the candidate (not in profile/resume): {names[:8]}: asking the owner")
        raise Stuck(f"{snap.get('host', 'the portal')} requires {', '.join(names[:8])}, which your profile/resume does not show. "
                    "If they are true for you, fill them in the open window and it continues; otherwise skip this job.")

    def vision_rescue(self, snap: dict, kind: str, why: str):
        """LAYER 4 (vision.py): the page is stuck for cache, code and the text AI. One vision action on a numbered box, through the same guards
        (no Cancel/Back/Delete, dry run never submits, same-job check, facts only, untrue ticks go to the owner). Returns "acted", or None when
        vision is off / its budget is used / nothing safe was proposed. Raises Stuck when the page needs the owner."""
        from . import plan as _plan
        from . import vision
        from .answerbank import bank_answer
        from .classify import FINAL

        if not vision.available():
            return None
        # Dec 4 audit: a latch here turned vision off for good after ANY submit-like click, even one that only produced validation errors; it was the
        # last log line of 3 of 4 "no progress" runs. A page that still shows the form after Submit is a page to look at.
        st = self.__dict__.setdefault("_vx", {"n": 0, "t0": None, "fails": 0})
        if not vision.budget_left(st):
            return None
        focus = None
        bad = [f for f in snap["fields"] if f["required"] and not f["value"] and f["kind"] != "file" and not f.get("checked")]
        try:
            focus = locate(snap, bad[0]["id"]) if bad else None
        except Exception:  # noqa: BLE001
            focus = None
        t0 = time.time()
        try:
            img, marks = vision.look(self.page, focus)
        except Exception as exc:  # noqa: BLE001
            self.log(f"vision: could not take the picture ({str(exc)[:60]})")
            return None
        if not marks:
            return None
        ctx = vision.context(self.job, self._facts_blob(), why, self.mem.get("history", []), marks)
        strong = st["fails"] > 0
        r = vision.ask(img, ctx, strong=strong)
        if (not r or str(r.get("action") or "none").lower() == "none") and not strong:
            r = vision.ask(img, ctx, strong=True)   # the fast model had nothing: the strong one looks once
        st["n"] += 1
        if not r:
            self.log("vision: no answer from the vision models")
            st["fails"] += 1
            return None
        a = str(r.get("action") or "").lower()
        q = str(r.get("question") or "").strip()[:120]
        self.log(f"vision ({str(r.get('_model', '')).split('/')[-1][:22]}, {time.time() - t0:.1f}s): {a} box {r.get('box')} "
                 f"{str(r.get('value') or '')[:30]!r} | asks: {q[:60]} | {str(r.get('why') or '')[:60]}")
        if a == "ask":
            raise Stuck(f"the page needs something only you can give: {q or str(r.get('why') or 'see the open window')[:120]}")
        if a not in ("click", "type", "tick"):
            st["fails"] += 1
            return None
        try:
            n = int(r.get("box") or 0)
        except (TypeError, ValueError):
            n = 0
        m = next((x for x in marks if x["n"] == n), None)
        if not m:
            st["fails"] += 1
            return None
        loc = self.page.locator(f'[data-vx="{n}"]').first
        fields = {f["id"]: f for f in snap["fields"]}
        buttons = {b["id"]: b for b in snap["buttons"]}
        before = state_key(snap)
        exec_ = self.__dict__.setdefault("_vx_exec", [])
        if a == "click":
            text = (m["text"] or "").strip()
            if _plan.BLOCKED.search(text) or vision.NAV.match(text):
                self.log(f"vision: refused to click {text!r}")
                st["fails"] += 1
                return None
            b = buttons.get(m["fp"])
            if b:
                self.press(snap, b)   # dry run / same job / going-in-circles checks
                if b.get("text") and exec_:
                    rec = plancache.make_record(snap, kind, list(exec_), b["text"], self.profile)
                    if rec:
                        rec["from_cache"] = False
                        self._plan_rec = rec   # learned by the loop when the page moves on without errors
            else:
                if FINAL.match(text) and self.dry:
                    self.log(f"DRY RUN: not pressing {text!r}")
                    return None
                if re.match(r"^(submit|send|finish|complete|confirm|apply)", text, re.I) and getattr(self, "seen_job", False) and not self._same_job(snap):
                    raise Stuck(f"this page is not the job '{self.job.get('title', '')[:60]}': not submitting")
                act.click(self.page, loc)
            exec_.clear()
            self._act = f"vision click {text[:30] or 'box ' + str(n)}"
        elif a == "type":
            v = str(r.get("value") or "").strip()
            asked = q or m["text"]
            banked = bank_answer({"label": asked, "type": "text", "kind": "text"}, self.profile) if asked else None
            if banked and banked[0]:
                v = banked[0]   # a standard question: the answer bank's value, not the model's
            elif not v or not (_plan._in_facts(v, self._facts_blob()) or v.lower() in _plan._NEUTRAL or re.fullmatch(r"(yes|no|\d{1,3}(\.\d+)?)", v.lower())):
                raise Stuck(f"the page asks '{asked[:80]}' and the answer is not in your profile")
            f = fields.get(m["fp"])
            ok = False
            if f:
                try:
                    ok = act.apply_answer(self.page, snap, dict(f, label=f["label"] or asked, q_conf="vision"), {"value": v, "source": "vision"})
                except Exception:  # noqa: BLE001
                    ok = False
            if not ok:
                try:
                    loc.fill(v, timeout=5000)
                    ok = True
                except Exception:  # noqa: BLE001
                    ok = False
            if not ok:
                st["fails"] += 1
                return None
            if f:
                exec_.append({"do": "set", "id": f["id"], "value": v})
            self._act = f"vision typed into {asked[:30]!r}"
        else:   # tick
            asked = q or m["text"]
            if not self._supported(asked):
                raise Stuck(f"the page wants '{asked[:80]}' ticked, which your profile/resume does not show")
            if not act.set_checkbox(self.page, loc, True):
                st["fails"] += 1
                return None
            if m["fp"] in fields:
                exec_.append({"do": "tick", "id": m["fp"], "value": "true"})
            self._act = f"vision ticked {asked[:30]!r}"
        self.settle(700)
        try:
            changed = state_key(snapshot(self.page)) != before
        except Exception:  # noqa: BLE001
            changed = True
        st["fails"] = 0 if changed else st["fails"] + 1
        return "acted"

    def ai_page(self, snap: dict, kind: str):
        """AI-driven page: one call -> a batch plan on element ids, executed in order (stops at the first click). Returns None to carry on
        (the loop re-observes), a (status, detail) to stop, or "unavailable" when no plan could be made (the caller falls back to the rules)."""
        from . import plan

        if getattr(self, "ai_pages", 0) >= 80:
            return "unavailable"
        self.ai_pages = getattr(self, "ai_pages", 0) + 1
        # A page that only shows the portal header (no labelled field, no Next/Save/Apply button) is still being drawn: give it time before the AI
        # sees it (Workday LSEG, Nov 18: right after "Continue Application" the AI judged the empty shell and quit with "no Apply button").
        def _empty(sn: dict) -> bool:
            labelled = [f for f in sn["fields"] if f["label"].strip()]
            move = any(re.match(r"^(next|continue|save|submit|review|apply|send)\b", b["text"], re.I) for b in sn["buttons"] if not b["disabled"] and not b["link"])
            # header + a "Save and Continue" button but no field and almost no text = the form body has not drawn yet (Workday, Nov 20: the AI then
            # planned 12 "set" actions on the header buttons). A real review page has no fields either but plenty of text.
            return (len(labelled) <= 1 and not move) or (not labelled and len(sn.get("text", "")) < 700)
        if _empty(snap):
            self.log("page looks empty (still loading): waiting before asking the AI")
            has_move = any(re.match(r"^(next|continue|save|submit|review|apply|send)\b", b["text"], re.I) for b in snap["buttons"] if not b["disabled"] and not b["link"])
            from . import vision as _vis
            # once a second; a page that already shows its Continue / Apply button is nearly drawn: 8 s at most. With eyes available, 5 s: a
            # page the reader cannot read (CSS labels, icon buttons) is not 'loading', and a real spinner makes the vision model answer none.
            for _ in range(8 if has_move else (5 if _vis.available() else 20)):
                self.page.wait_for_timeout(1000)
                snap = snapshot(self.page)
                if not _empty(snap):
                    break
            if _empty(snap) and classify(snap) in ("form", "unknown"):
                # still "empty" for the page reader after the wait: labels drawn by CSS / icons, buttons without text. Eyes before the text AI
                # (it only guesses here: a CSS-labelled name box and an icon-only arrow were planned as "upload resume" twice, 30 s each).
                rv = self.vision_rescue(snap, kind, "the page reader sees no labelled field and no button here")
                if rv == "acted":
                    self.ai_pages -= 1
                    return None
        # The page was re-read while we waited: it may now be a page the rules own (Workday drew "Create Account" 5-10 s after "Apply Manually",
        # CBA Nov 19: the AI got it, typed the email and quit with "need a password"). Sign-in / account / code / closed / done pages are never the AI's:
        # hand them back so the loop dispatches them to their handlers (which hold the portal password and the mail watcher).
        now = classify(snap)
        if now not in ("form", "unknown"):
            self.ai_pages -= 1
            self.log(f"page became '{now}' while waiting: handing it to the {now} handler")
            return self.handle(now, snap, 0)
        # A page of this portal that already worked once is replayed from the cache: no dropdown reading, no AI call (owner idea, Nov 23)
        pl, self._plan_sig, self._plan_from_cache = None, "", False
        if os.environ.get("APPLYBOT_NO_CACHE") != "1":
            try:
                pl, self._plan_sig = plancache.build_plan(snap, kind, self.profile)
            except Exception as exc:  # noqa: BLE001 - the cache is an optimisation only
                self.log(f"plan cache skipped ({str(exc)[:60]})")
                pl = None
            if pl:
                self._plan_from_cache = True
                self.log("replaying the cached plan for this page: no AI call")
        # LAYER 2 (owner, Nov 24: "first cache, then programmatic, then AI"): fields the answer bank knows (name, e-mail, phone, signature date,
        # EEO answers...) are typed by code, once per page state. If that leaves nothing required empty, the page moves on with NO AI call;
        # otherwise the AI plans only what is left. Before this, every non-Workday page went from the cache straight to the AI, which then
        # improvised standard fields (Nov 24: a signature "Date" planned as the date of birth; "Name"/"Date" refused as unreadable).
        if not pl:
            bank_key = f"{snap.get('url', '')[:80]}|{len(snap['fields'])}|{'|'.join(sorted(f['label'][:20] for f in snap['fields']))[:300]}"
            done_keys = self.__dict__.setdefault("_bank_pages", set())
            if bank_key not in done_keys:
                done_keys.add(bank_key)
                from . import workday as _wd

                n_bank = _wd._generic(self, snap, set())
                if n_bank:
                    self.log(f"answer bank filled {n_bank} field(s) by code")
                    r = _wd._move_or_ai(self)
                    if r != "ai":
                        self.ai_pages -= 1   # no AI call was made for this page
                        if r is None:
                            self.log("every required field answered by code: moved on without the AI")
                        return r
                    snap = snapshot(self.page)
        # Custom dropdowns show no options until opened: without them the AI invents a wording ("B.E.", "Yes") that is not in the list
        # (CBA Workday Nov 19: "Undergraduate / Graduate / Postgraduate" looped for 6 minutes). Open each empty one once and read its list.
        cache = self.__dict__.setdefault("_opt_cache", {})
        n_read = 0
        for f in snap["fields"]:
            if not pl and f["kind"] == "combo" and not f["value"] and not f["options"] and f["label"].strip() and n_read < 14:
                loc = locate(snap, f["id"])
                try:
                    if act._wd_multi(loc):   # search-style multiselect: its list is the search result, not a fixed set
                        continue
                except Exception:  # noqa: BLE001
                    pass
                ck = (f.get("block") or "") + "|" + (f.get("name") or f["label"][:200])
                if ck not in cache:
                    n_read += 1
                    cache[ck] = (act.read_combo_options(self.page, loc), act.LAST_READ_COMPLETE)
                f["options"], f["options_complete"] = list(cache[ck][0]), cache[ck][1]
        _t_ai = time.time()
        if not pl:
            pl = plan.ask_ai(self.ai, self.job, self.profile, self.mem, snap)
        if not self._plan_from_cache and time.time() - _t_ai > 25:   # a slow AI call (rate-limited keys, a fallback model) shows as a silent gap: say so
            self.log(f"the AI took {int(time.time() - _t_ai)} s to answer this page (rate-limited or slow model)")
        if not pl:
            return "unavailable"
        self.mem["notes"] = str(pl.get("note") or "")[:300]
        fb: list[str] = []
        facts = self._facts_blob()
        acts = plan.check_plan(pl, snap, self._supported, fb, facts=facts, city=str((self.profile.get("personal") or {}).get("city") or ""), profile=self.profile)
        self._ask_if_unanswerable(snap, acts)
        self._prune_unsupported_skills()
        acts = self._trim_optional(acts, snap)
        bogus = [a for a in acts if a.get("do") in ("set", "tick") and a.get("id") not in {f["id"] for f in snap["fields"]}]
        good = [a for a in acts if a.get("do") in ("set", "tick", "upload") and a.get("id") in {f["id"] for f in snap["fields"]}]
        if len(bogus) >= 3 and not good:
            self.log(f"the plan targets {len(bogus)} ids that are not fields (page chrome / not drawn yet): waiting and looking again")
            self.page.wait_for_timeout(3000)
            return None
        fixes = self._profile_corrections(snap, acts)
        if fixes:
            self.log("correcting values that differ from the profile: " + "; ".join(f["why"] for f in fixes)[:200])
            acts = fixes + acts
        self._refused = bool(fb)
        if fb:   # the AI reads this next turn (history): it is told exactly what it left empty
            self.mem["history"].append({"page": f"{kind} | {snap['title'][:40]}", "action": "(my plan was refused before the click)", "result": "refused: " + fb[0]})
        fields = {f["id"]: f for f in snap["fields"]}
        buttons = {b["id"]: b for b in snap["buttons"]}
        snap_plan = snap
        sets = ticks = 0
        dropped, clicked, failed_sets = [], "", []
        self.log(f"{'cached plan' if self._plan_from_cache else 'AI plan'} ({len(acts)}): {pl.get('note', '')[:120]}")
        if any(a.get("do") == "_dropped" and "unknown field" in str(a.get("_drop", "")) for a in acts):   # say exactly what was refused and which fields exist
            self.log("refused: " + "; ".join(f"{a.get('id')}={str(a.get('value', ''))[:14]!r} known={a.get('id') in fields}" for a in acts if a.get("do") == "_dropped")[:300])
            self.log("date-like fields: " + ", ".join(f"{f['id']}|{f['kind']}|{f['label'][:14]}|{f.get('name', '')[:22]}|{f.get('placeholder', '')}" for f in snap["fields"] if re.search(r"from|to\b|month|year|date|mm|yyyy", f"{f['label']} {f.get('name', '')} {f.get('placeholder', '')}", re.I))[:700])
        for a in acts:
            do, i, v = a["do"], a.get("id", ""), str(a.get("value", ""))
            if do == "_dropped":
                dropped.append(f"{a.get('do')}:{i} {a.get('_drop', '')}")
                continue
            try:
                if do == "set":
                    f = fields[i]
                    # Refuse a value that is "not an option" only when the list was read COMPLETELY (a native select, or a short list). A long / recycled /
                    # scrolling list renders only some rows: its first rows are not the whole list, and refusing everything outside them looped forever
                    # (Allstate Workday, Nov 23: "State: Karnataka is not an option" while the State list holds it further down).
                    real_opts = [o for o in (f.get("options") or []) if not re.match(r"^(select|choose|please|--)", o.strip(), re.I)]
                    complete = bool(real_opts) and (f["kind"] == "select" or bool(f.get("options_complete")))   # partial lists are searched, never judged
                    if f["kind"] in ("combo", "select") and f.get("options") and complete and not match_option(v, f["options"]):
                        failed_sets.append(f"{f['label'][:40]}: '{v[:30]}' is not one of the options {[o[:40] for o in f['options'][:8]]}")
                        dropped.append(f"set:{f['label'][:30]} value not in options")
                        continue
                    if f["kind"] in ("combo", "select") and f.get("options"):
                        v = match_option(v, f["options"]) or v
                    if f["kind"] in ("text", "email", "tel", "number", "date", "textarea", "code"):
                        v = self._fit_phone(snap, f, v)
                        act.set_text(self.page, locate(snap, i), v)
                        sets += 1
                    elif self.set_field(snap, f, v):
                        shown = self._wrong_value(f, getattr(self, "_fb_pick", "") if self._fb_ok else v) if f["kind"] in ("combo", "select") else ""
                        self._fb_pick = ""
                        if shown:   # the click landed on another row: never carry a wrong value forward
                            dropped.append(f"set:{f['label'][:30]} shows '{shown[:20]}'")
                            failed_sets.append(f"{f['label'][:40]}: shows '{shown[:30]}' but must be '{v[:30]}'")
                            self.__dict__.setdefault("_hard_wrong", set()).add(f["label"][:40])
                        else:
                            sets += 1
                    elif self._field_shows(f, v):
                        sets += 1   # the control did take the value (Workday buttons never echo a click the way our check expects)
                    else:
                        dropped.append(f"set:{f['label'][:30]} not set")
                        failed_sets.append(f"{f['label'][:40]}: could not be set to '{v[:30]}'" + (f" (options {[o[:40] for o in f['options'][:8]]})" if f.get("options") else ""))
                elif do == "tick":
                    f = fields[i]
                    if act.apply_answer(self.page, snap, f, {"value": "true" if v.strip().lower() in ("true", "yes", "1", "checked") else "false", "source": "ai"}):
                        ticks += 1
                elif do == "upload":
                    up_key = snap["host"] + "|" + (fields.get(i) or {}).get("label", "")[:40]
                    done_up = self.__dict__.setdefault("_uploaded", set())
                    if self._resume_listed(snap) or up_key in done_up:   # already attached once in this run: a second upload only re-opens the "overwrite?" dialog
                        continue
                    if act.upload(self.page, locate(snap, i), self.resume):
                        done_up.add(up_key)
                        sets += 1
                    else:   # never count an upload the page did not take: the AI is told, so it tries another upload box / button instead of chasing a vague error
                        failed_sets.append(f"{f_label(fields, i)}: the resume was not accepted by the page (no file name shown); try the page's Select File / Upload button")
                        self.log("resume upload: the page did not show the file after trying twice")
                elif do == "click":
                    if re.match(r"^(apply|i'?m interested|start (my )?(application|applying)|submit|send application|finish|complete application|next|save and continue|continue)", buttons[i]["text"].strip(), re.I) and not self._same_job(snap):
                        return "needs_you", f"This page is a different job from '{self.job.get('title', '')}' ({snap.get('title', '')[:60]}): not applying to it"
                    if self.dry and re.match(r"^(submit|send application|send|finish|complete application|confirm)", buttons[i]["text"].strip(), re.I):
                        return "needs_you", "DRY RUN: everything filled, stopped before the final Submit"
                    gate = self.__dict__.setdefault("_gate", {})
                    for fs in failed_sets:
                        gate[fs.split(":")[0]] = gate.get(fs.split(":")[0], 0) + 1
                    stubborn = bool(failed_sets) and all(gate.get(fs.split(":")[0], 0) >= 3 and fs.split(":")[0] not in self.__dict__.get("_hard_wrong", set()) for fs in failed_sets) and not snap["errors"]
                    if stubborn:
                        self.log("the same field was refused 3 times but the page shows no error: pressing the button and letting the portal validate")
                    if failed_sets and not stubborn and re.match(r"^(next|continue|save|submit|review|send)", buttons[i]["text"].strip(), re.I):
                        # a field was not accepted: moving on only produces the same error page. Look again; the AI is told what failed.
                        self.mem["history"].append({"page": f"{kind} | {snap['title'][:40]}", "action": "(I did not press " + buttons[i]["text"].strip() + ": a field was not accepted)",
                                                    "result": "failed: " + " | ".join(failed_sets)[:400]})
                        self.log("not pressing the button: " + failed_sets[0][:150])
                        self.page.wait_for_timeout(500)
                        return None
                    self._close_pickers(snap)
                    if re.match(r"^(next|continue|save|submit|review|send|finish)", buttons[i]["text"].strip(), re.I):
                        self._precheck_before_move()
                        snap = snapshot(self.page)   # ids change per snapshot: find the same button again
                        nb = next((b for b in snap["buttons"] if b["text"].strip() == buttons[i]["text"].strip() and not b["disabled"]), None)
                        if nb:
                            buttons[i] = nb
                    self.press(snap, buttons[i])
                    clicked = buttons[i]["text"].strip()
                    break
                elif do == "code":
                    self._act = "AI plan: read the e-mailed code from Gmail"
                    return self.do_otp(snap)
                elif do == "link":
                    self._act = "AI plan: read the verification link from Gmail"
                    return self.do_verify_email(snap)
                elif do == "wait":
                    self.page.wait_for_timeout(3500)
                    break
                elif do == "ask":
                    # A question about WHERE a button is (or about a page that has no real field yet) means the portal is still drawing the page
                    # (Workday LSEG, Nov 18: right after "Continue Application" the AI gave up with "where is the Apply button?"). Wait and look again.
                    real_fields = [f for f in snap["fields"] if f["label"].strip() and f["kind"] not in ("file",)]
                    if getattr(self, "_ask_waits", 0) < 4 and (re.search(r"\b(where|which|button|link|page|load)", v, re.I) or len(real_fields) <= 2):
                        self._ask_waits = getattr(self, "_ask_waits", 0) + 1
                        self.log(f"page may still be loading: waiting instead of asking ({self._ask_waits}/4)")
                        self.page.wait_for_timeout(6000)
                        return None
                    return "needs_you", "Needs a fact I don't have: " + v[:200]
                elif do == "done":
                    # "applied" only when the PAGE says so: an AI that merely believes it finished must not mark a job applied (mock Workday run, Nov 23:
                    # "done" on the Review page reported applied while Submit had never been pressed)
                    try:
                        fresh = snapshot(self.page)
                        confirmed = classify(fresh) == "submitted"
                    except Exception:  # noqa: BLE001
                        confirmed = False
                    if confirmed:
                        return "applied", "Submitted (the page confirms it: " + str(a.get("why", ""))[:100] + ")"
                    self.log("AI said done, but the page shows no confirmation: continuing")
                    self.mem["history"].append({"page": "page", "action": "(AI said done)", "result": "refused: the page does not show an application-submitted message; press the final Submit"})
                    return None
                elif do == "stop":
                    why = (v or str(a.get("why", "")))[:200]
                    # "cannot sign in / no credentials" on a page that is still drawing (or whose sign-in the SYSTEM handles) is not a reason to end the
                    # run: Workday's sign-in options appear a few seconds after the page (Nov 20: a half-drawn page ended a whole application)
                    if re.search(r"sign.?in|log.?in|credential|password|account|not (yet )?(loaded|visible|available)|still loading", why, re.I) and getattr(self, "_stop_waits", 0) < 4:
                        self._stop_waits = getattr(self, "_stop_waits", 0) + 1
                        self.log(f"the AI wanted to stop ({why[:60]}): the page may still be drawing, waiting and looking again ({self._stop_waits}/4)")
                        self.page.wait_for_timeout(4000)
                        return None
                    return "needs_you", "Cannot continue safely: " + why
            except Exception as exc:  # noqa: BLE001
                dropped.append(f"{do}:{i} failed ({str(exc)[:50]})")
        if dropped:
            self.log("AI plan, skipped: " + "; ".join(dropped[:5]))
        self._act = f"AI plan: {sets} fields set, {ticks} ticked" + (f", clicked '{clicked.lower()}'" if clicked else "")
        self._plan_rec = None
        if clicked and not failed_sets and os.environ.get("APPLYBOT_NO_CACHE") != "1":
            try:
                rec = plancache.make_record(snap_plan, kind, [a for a in acts if a.get("do") in ("set", "tick", "upload")], clicked, self.profile)
                if rec:
                    rec["from_cache"] = self._plan_from_cache
                    self._plan_rec = rec
            except Exception:  # noqa: BLE001
                self._plan_rec = None
        return None

    def _held_fact(self, reason: str) -> str:
        """If the AI's "needs a fact" reason names something the profile already holds, return that fact ('' otherwise)."""
        pr = self.profile
        pe, edu, exp = pr.get("personal") or {}, pr.get("education") or [], pr.get("experience") or []
        checks = [
            (r"college|universit|school|institution|degree|education|qualification|graduat", "; ".join(f"{x.get('degree')} {x.get('field')}, {x.get('institution')}, {x.get('end_year')}" for x in edu[:3] if x.get("institution"))),
            (r"employer|company|work history|job title|experience", "; ".join(f"{x.get('title')} at {x.get('employer')}" for x in exp[:3] if x.get("employer"))),
            (r"e-?mail", str(pe.get("email") or "")),
            (r"phone|mobile|contact number", str(pe.get("phone") or "")),
            (r"\bcity\b|\bstate\b|address|location|pin ?code|postal", ", ".join(str(pe.get(k) or "") for k in ("address", "city", "state", "pincode") if pe.get(k))),
            (r"first name|last name|full name|\bname\b", str(pe.get("full_name") or "")),
        ]
        for rx, fact in checks:
            if fact and re.search(rx, reason, re.I):
                return fact
        return ""

    def ai_step(self, snap: dict, kind: str):
        """Ask the brain for the next action; None = it had nothing to add, "acted" = something was done, (status, detail) = stop."""
        if self.ai_steps >= 30:
            return None
        self.ai_steps += 1
        from .plan import facts_text

        # ONE fact set for every AI path (Dec 4 audit: this fallback got a shorter profile without DOB / gender / address / resume and
        # asked the owner for facts the planner had)
        act_ = brain.decide(self.ai, self.job, facts_text(self.profile, 3500), self.mem, snap)
        if not act_:
            return None
        if act_.get("action") == "ask_owner":
            # "I don't have that fact" is checked against the profile: a fast model said it for a college that IS in the facts (mock runs, Nov 23). Refuse and point at the fact.
            held = self._held_fact(str(act_.get("reason") or ""))
            if held:
                self.log(f"AI asked for a fact the profile holds ({held[:60]}): refusing, it must use it")
                self.mem["history"].append({"page": f"{kind} | {snap['title'][:40]}", "action": "(AI asked the owner for a fact)", "result": f"refused: the candidate facts DO contain it: {held}. Fill the field with it."})
                return None
        ok, why = brain.validate(act_, snap, self.mem)
        self.log(f"AI decides: {act_.get('action')} {act_.get('button') or ''} | {act_.get('reason', '')[:110]}" + ("" if ok else f" | REFUSED: {why}"))
        if not ok:
            self.mem["history"].append({"page": f"{kind} | {snap['title'][:40]}", "action": f"(AI proposed {act_.get('action')} {act_.get('button') or ''})", "result": f"refused: {why}"})
            return None
        a = act_["action"]
        if a == "wait":
            self._act = "wait"
            self.page.wait_for_timeout(4000)
            return "acted"
        if a == "click":
            b = next(x for x in snap["buttons"] if x["text"].strip().lower() == act_["button"].strip().lower() and not x["disabled"])
            self.press(snap, b)
            return "acted"
        if a == "fill":
            done, missed, taken = 0, [], set()
            for want in act_["fields"]:
                f = brain.match_field(snap["fields"], want["label"], taken)
                if not f or not want["value"]:
                    missed.append(want["label"][:40])
                    continue
                taken.add(f["id"])
                try:
                    v = want["value"]
                    if f["kind"] == "checkbox":
                        v = "true" if str(v).strip().lower() in ("true", "yes", "checked", "tick", "1") else "false"
                        if v == "true" and not self._supported(f["label"]):
                            missed.append(f["label"][:30] + " (not in the resume: left unticked)")
                            if f.get("required") and not f.get("checked"):
                                self._unanswerable(snap, [f["label"]])
                            continue
                    elif f.get("options"):   # a choice: the page's own option text
                        from .answers import match_option

                        v = match_option(v, f["options"]) or v
                    if act.apply_answer(self.page, snap, f, {"value": v, "source": "ai"}):
                        done += 1
                    else:
                        missed.append(want["label"][:40] + " (not set)")
                except Exception:  # noqa: BLE001
                    missed.append(want["label"][:40] + " (error)")
            self.log(f"AI fill: {done} set" + (f"; not matched / not set: {missed[:6]}" if missed else ""))
            self._act = f"filled {done} field(s) (AI)"
            return "acted" if done else None
        if a == "get_code":
            self._act = "read the code from Gmail"
            return self.do_otp(snap) or "acted"
        if a == "ask_owner":
            return "needs_you", "Needs a fact I don't have: " + act_.get("reason", "")[:200]
        if a == "give_up":
            return "needs_you", "Cannot continue safely: " + act_.get("reason", "")[:200]
        if a == "done":   # an AI opinion is not proof: only the page's own confirmation is (Nov 24 audit)
            try:
                confirmed = classify(snapshot(self.page)) == "submitted"
            except Exception:  # noqa: BLE001
                confirmed = False
            if confirmed:
                return "applied", "Submitted (the page confirms it)"
            self.mem["history"].append({"page": "page", "action": "(AI said done)", "result": "refused: the page does not confirm a submitted application"})
            return None
        return None

    def do_unknown(self, snap: dict, same: int) -> tuple[str, str] | None:
        if re.search(r"currently unavailable|temporarily unavailable|under maintenance|service unavailable|try again later|something went wrong", snap["text"][:600], re.I) or "community.workday.com" in snap["host"]:
            self.outage = getattr(self, "outage", 0) + 1   # the portal is down / throttling: wait, then open the job again (the saved draft resumes)
            if self.outage <= 4:
                self.log(f"portal says it is unavailable: waiting 25 s and reopening ({self.outage}/4)")
                self.page.wait_for_timeout(25000)
                try:
                    self.page.goto(self.job["url"], wait_until="domcontentloaded", timeout=45000)
                except Exception:  # noqa: BLE001
                    pass
                return None
            return "needs_you", "The portal stayed unavailable (its own outage): try again later"
        no = next((b for b in snap["buttons"] if not b["disabled"] and self.COOKIE_NO.match(b["text"].strip())), None)
        if no and same < 3:   # a cookie wall that covers the page: reject non-essential (privacy-friendly), then look again
            self.log(f"cookie wall: '{no['text']}'")
            act.click(self.page, locate(snap, no["id"]))
            self.page.wait_for_timeout(1500)
            return None
        btns = [b for b in snap["buttons"] if not b["disabled"] and not AVOID.match(b["text"]) and not SOCIAL.search(b["text"])]
        pick = next((b for b in btns if APPLY_WORDS.match(b["text"]) or FINAL.match(b["text"]) or NEXT.match(b["text"])), None)
        if pick:
            self.press(snap, pick)
            return None
        if not snap["text"].strip() and not snap["fields"] and not snap["buttons"]:   # blank page (slow portal / failed script): wait, then reload once or twice
            self.blank = getattr(self, "blank", 0) + 1
            if self.blank in (2, 4):
                self.log("blank page: reloading")
                try:
                    self.page.reload(wait_until="domcontentloaded", timeout=40000)
                except Exception:  # noqa: BLE001
                    pass
            self.page.wait_for_timeout(3000)
            if self.blank < 10:
                return None
            return "needs_you", f"The page stayed blank ({snap['host']})"
        if same == 0:   # slow page: wait and look again
            self.page.wait_for_timeout(4000)
            return None
        self.log("buttons: " + " | ".join(b["text"][:25] for b in snap["buttons"][:12]))
        r = self.ai_step(snap, "unknown")
        if r == "acted":
            return None
        if r:
            return r
        return "needs_you", f"Unfamiliar page ({snap['title'][:60]}); buttons: " + ", ".join(b["text"][:20] for b in snap["buttons"][:8])

    def _press(self, snap: dict, rx: re.Pattern) -> tuple[str, str] | None:
        btn = None
        for b in snap["buttons"]:
            if b["disabled"] or SOCIAL.search(b["text"]) or AVOID.match(b["text"]):
                continue
            if rx.search(b["text"]):
                if not b["link"] or b.get("primary"):
                    btn = b
                    break
                btn = btn or b
        if not btn:
            self.page.keyboard.press("Enter")
            return None
        act.click(self.page, locate(snap, btn["id"]))
        self.settle(700)
        return None
