"""What the decider can DO: one action on one element (by its ref from observe.py), with a read-back. Each tool returns
{"ok": bool, "detail": "<what happened, in words>"} and never raises; a tool may also return {"final": (status, detail)} when the run is over
(dry run stopped before Submit).

The robust widget code that already exists is reused here (actions.py: real typing with retype / JS fallbacks, native selects, custom and
search dropdowns with strict option matching, checkboxes, verified uploads). The difference from the old runner: the element is chosen by
the model from the browser's own tree (aria refs), the result is reported back in words, and NO tool decides what to do next.

Hard gates (the only rules that refuse an action) live in `gate()`: dry run never presses the final Submit, the final Submit / Apply is never
pressed for another job, never sign out / withdraw / delete an application or account, never social sign-in buttons, never informational links.
"""
from __future__ import annotations

import os
import re
import time

from . import actions as act
from . import choose

TOOLS = ["fill", "check", "click", "upload", "key", "scroll", "wait", "ask_owner", "done", "give_up"]
CHANGES_PAGE = {"click", "key"}   # at most one of these per turn, and it comes last (an upload is a fill: "upload, then Submit" is one turn)

FINAL_RX = re.compile(r"^\W*(submit( (my|your|the))?( job)?( application)?|send( (my|the))?( application)?|finish( application)?|complete( (my|the))? application|"
                      r"confirm( and submit)?|review and submit|submit (&|and) apply|agree and submit|apply now|apply)\W*$", re.I)
SUBMIT_ONLY = re.compile(r"^\W*(submit( (my|your|the))?( job)?( application)?|send( (my|the))?( application)?|finish( application)?|complete( (my|the))? application|"
                         r"confirm( and submit)?|review and submit|submit (&|and) apply|agree and submit)\W*$", re.I)
NEVER = re.compile(r"\b(sign ?out|log ?out|withdraw|delete (my |this |the )?(application|account|profile|candidate)|deactivate|unsubscribe|"
                   r"save (as|for) (a )?draft|save for later|report (this )?job|share (this )?job|"
                   r"(sign in|log in|continue|apply) with (google|linkedin|facebook|apple|microsoft|indeed|github|seek)|"
                   r"view (a )?short ad|site-?wide access)\b", re.I)
SOCIAL_ONLY = re.compile(r"^\W*(google|linkedin|facebook|apple|microsoft|github|indeed|x|twitter)\W*$", re.I)


def _loc(page, ref: str):
    return page.locator(f"aria-ref={ref}")


_INFO_JS = """e => ({tag: e.tagName.toLowerCase(), type: (e.getAttribute('type') || '').toLowerCase(), role: e.getAttribute('role') || '',
  popup: e.getAttribute('aria-haspopup') || '', auto: e.getAttribute('aria-autocomplete') || '', list: !!e.getAttribute('list'),
  ce: !!e.isContentEditable, wd: e.getAttribute('data-automation-id') || '', checked: !!e.checked, href: e.getAttribute('href') || '',
  text: (e.innerText || e.value || '').trim().slice(0, 80), disabled: !!(e.disabled || e.getAttribute('aria-disabled') === 'true')})"""


def info(page, ref: str) -> dict:
    try:
        return _loc(page, ref).evaluate(_INFO_JS, timeout=2500) or {}
    except Exception:  # noqa: BLE001
        return {}


def _read_value(page, ref: str, inf: dict) -> str:
    loc = _loc(page, ref)
    try:
        if inf.get("tag") == "select":
            return loc.evaluate("e => { const o = e.options[e.selectedIndex]; return o ? (o.textContent || '').trim() : ''; }", timeout=1500) or ""
        chips = act.selected_items(loc)   # a search list keeps its choice as chips; its own input is empty after a pick
        if chips:
            return "; ".join(chips)
        if inf.get("tag") in ("input", "textarea"):
            if inf.get("type") in ("checkbox", "radio"):
                return "checked" if loc.is_checked(timeout=1500) else "not checked"
            return loc.input_value(timeout=1500) or ""
        chips = act.selected_items(loc)
        if chips:
            return "; ".join(chips)
        # a listbox that holds its own rows (Google Forms): its value is the SELECTED row. Its inner text lists every row while it is open, so
        # "w in h" passed for any choice (Dec 5 Knowledgesprint read-back: 'Choose Desktop Support Engineer ...').
        sel = loc.evaluate("""e => { if (e.getAttribute('role') !== 'listbox' && e.tagName !== 'UL') return null;
            const s = [...e.querySelectorAll('[role=option][aria-selected=true]')].map(o => (o.innerText || o.textContent || o.getAttribute('data-value') || '').replace(/\\s+/g, ' ').trim()).filter(Boolean);
            return s.length ? s.join('; ') : (e.querySelector('[role=option]') ? '' : null); }""", timeout=1500)
        if sel is not None:
            return sel
        return (loc.inner_text(timeout=1500) or "").strip()[:120]
    except Exception:  # noqa: BLE001
        return ""


def _clear_leftover(page, loc, value: str) -> None:
    """After a failed pick, the search text WE typed stays in the box ("FastAPI" in a skills box: the model spent two turns on Backspace, and
    some pages refuse a step while unpicked text sits in a list box). Clear it only when the box holds part of what we typed."""
    try:
        v = loc.evaluate("e => (e.tagName === 'INPUT' && e.type !== 'hidden') ? e.value : null", timeout=1000)
        # only in a box that keeps its choices as chips: in a single-choice box the text may BE the current choice ("Pune")
        if v and _norm(v) and _norm(v) in _norm(value) and act.selected_items(loc):
            loc.fill("", timeout=2000)
            _close_list(page, loc)
    except Exception:  # noqa: BLE001
        pass


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(t or "").lower()).strip()


def _shows(have: str, want: str) -> bool:
    h, w = _norm(have), _norm(want)
    if not w:
        return True
    if not h or re.match(r"^(select|choose|please|search)\b", h):
        return False
    if h == w or w in h or (len(h) > 2 and h in w):
        return True
    if re.search(r"\d\.\d", want) and not re.search(r"\d\.\d", have):
        return False   # "0.67" typed, "067" kept: the box dropped the point and holds another number (Dec 5 Ensemble experience years)
    hd, wd = re.sub(r"\D", "", have), re.sub(r"\D", "", want)
    # a phone box that writes its country code in front ("+91 98765 43210" for 9876543210: DataArt, Dec 5) still holds the number
    return bool(wd) and (hd == wd or (len(wd) >= 7 and hd.endswith(wd) and len(hd) - len(wd) <= 3))


def _options_offered(page, loc) -> list[str]:
    """Open a custom list and read the rows it offers (so a failed choice can be retried with the page's own wording)."""
    rows: list[str] = []
    try:
        if not act.visible_options(page, loc):
            act.click(page, loc)
            page.wait_for_timeout(600)
        rows = [t.strip() for _o, t in act.visible_options(page, loc) if t.strip()][:40]
        _close_list(page, loc)
    except Exception:  # noqa: BLE001
        pass
    return rows


# ------------------------------------------------------------------------------------------------ the tools
FILL_SECONDS = 75   # ONE clock per field, shared by every picker below (Dec 5 DataArt: one Location fill ran 327 s through the stages)
_fill_end = 0.0


def _late() -> bool:
    import time as _t
    return bool(_fill_end) and _t.time() > _fill_end


def _timeout_result(value: str) -> dict:
    return {"ok": False, "detail": f"gave up on this field after {FILL_SECONDS} s: no row of its list means {value[:50]!r} (fill again with one of the list's exact texts, or open it with a click and pick an option ref)"}


def fill(run, ref: str, value: str, required: bool = False, label: str = "") -> dict:
    global run_hint, _fill_end
    import time as _t
    _fill_end = _t.time() + FILL_SECONDS
    page = run.page
    run_hint = str(((getattr(run, "profile", {}) or {}).get("personal") or {}).get("country") or "")
    loc = _loc(page, ref)
    inf = info(page, ref)
    if not inf:
        return {"ok": False, "detail": f"[{ref}] is not on the page any more"}
    if inf.get("disabled"):
        return {"ok": False, "detail": f"[{ref}] is disabled"}
    value = str(value)
    act.start_budget(35)
    tag, typ, role, popup = inf.get("tag"), inf.get("type"), inf.get("role"), inf.get("popup")
    try:
        if typ == "file":
            return upload(run, ref, value or "resume")
        if typ in ("checkbox", "radio") or role in ("checkbox", "radio", "switch"):
            return check(run, ref, value)
        if not value.strip():   # Dec 5 DataArt: fill '' on an unnamed list ran 310 s through every picker; there is nothing to choose
            return {"ok": False, "detail": f"no value given for [{ref}]: say what to put there (to open a list, click it)"}
        if tag == "select" and loc.evaluate("e => e.multiple", timeout=1500):
            # a native MULTI-select: every value ADDS to the selection ("Pune; Mumbai" or one per fill). Form lab: each fill replaced the last.
            opts = loc.evaluate("e => Array.from(e.options).map(o => (o.textContent || '').trim())", timeout=1500) or []
            have = loc.evaluate("e => Array.from(e.selectedOptions).map(o => (o.textContent || '').trim())", timeout=1500) or []
            want = [choose.match_option(v.strip(), opts) for v in re.split(r"[;,]", value) if v.strip()]
            missing = [v.strip() for v, w in zip(re.split(r"[;,]", value), want) if v.strip() and not w]
            new = list(dict.fromkeys(have + [w for w in want if w]))
            if new:
                loc.select_option(label=new, timeout=4000)
            got = loc.evaluate("e => Array.from(e.selectedOptions).map(o => (o.textContent || '').trim())", timeout=1500) or []
            if missing:
                return {"ok": bool(set(got) - set(have)), "detail": f"selected {got}; not offered: {missing} (the list offers {opts[:30]})"}
            return {"ok": True, "detail": f"selected {got}"}
        if typ == "time":   # <input type=time> takes HH:MM only (the model wrote "Weekdays 10am-6pm IST")
            m = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", value, re.I)
            if not m:
                return {"ok": False, "detail": "this box takes a clock time like 11:00 (HH:MM)"}
            h, mi = int(m.group(1)) % 24, int(m.group(2) or 0)
            if (m.group(3) or "").lower() == "pm" and h < 12:
                h += 12
            hhmm = f"{h:02d}:{mi:02d}"
            loc.fill(hhmm, timeout=4000)
            got = _read_value(page, ref, inf)
            return {"ok": got == hhmm, "detail": f"now shows {got!r}" if got == hhmm else f"typed {hhmm} but the box shows {got!r}"}
        if tag == "select":
            ok = act.set_select(page, loc, value)
            got = _read_value(page, ref, inf)
            if ok and _shows(got, value) or (ok and got and not re.match(r"^(select|choose|please)", got, re.I)):
                return {"ok": True, "detail": f"chose {got[:60]!r}"}
            opts = loc.evaluate("e => Array.from(e.options).map(o => (o.textContent || '').trim()).filter(Boolean).slice(0, 60)", timeout=1500) or []
            return {"ok": False, "detail": f"no option means {value[:50]!r}; the list offers: {opts}"}
        is_list = (role in ("combobox", "listbox") or popup in ("listbox", "true", "menu", "grid", "tree") or inf.get("auto") in ("list", "both")
                   or inf.get("list") or act._wd_multi(loc) or inf.get("wd") in ("searchBox",))
        free_text = (tag == "input" and inf.get("type") in ("", "text", "search") and not act._wd_multi(loc)
                     and (inf.get("auto") in ("list", "both") or role == "combobox"))
        if free_text and not _strict_list_question(loc, value):
            # A suggestion box that ACCEPTS typing (SmartRecruiters job title / company / city / dates, Lever location...): Dec 5 Bosch dry run,
            # every such field was treated as a pick-only list and failed after ~20 s. Type the value; take a suggestion only when one IS the value.
            r = _type_with_suggestions(page, loc, ref, inf, value)
            if r:
                return r
        datey = (popup == "dialog" or inf.get("type") in ("date", "month") or bool(re.search(r"\b(from|to|date|start|end|month|year|dob|birth|since|until)\b",
                 f"{label} {act._wd_question(loc)} {inf.get('text', '')}", re.I))) and _month_year(value) is not None and inf.get("wd", "").find("dateSection") < 0
        if datey and (popup or role == "combobox" or inf.get("type") in ("date", "month")):   # a calendar opens: pick in it (no calendar = None, typing goes on)
            dp = date_pick(run, loc, ref, value)
            if dp:
                return dp
        if _late():
            return _timeout_result(value)
        if is_list and tag == "button" and not act._wd_multi(loc):
            # a button that opens a list (country-code pickers, SmartRecruiters / Lever selects): the tree picker first, it sees shadow DOM rows
            tp0 = tree_pick(page, loc, ref, inf, value)
            if tp0 and tp0.get("ok"):
                return tp0
        tp_first = None
        if is_list and tag != "button" and not act._wd_multi(loc):
            tp_first = tree_pick(page, loc, ref, inf, value)
            if tp_first and tp_first.get("ok"):
                return tp_first
        if is_list and _late():
            return _timeout_result(value)
        if is_list:
            act.LAST_COMBO, act.LAST_FALLBACK, act.PICKED_FALLBACK = "", "", False   # never report the PREVIOUS field's outcome
            question = act._wd_question(loc) or ""
            skills = bool(re.search(r"skill|technolog|tools?\b|competenc", f"{question} {value}", re.I)) and not re.search(r"hear about|source", question, re.I)
            act.CTX_REQUIRED = bool(required) and not skills   # a skills box never takes "Other" as a skill
            ok = act.set_combo(page, loc, value)
            page.wait_for_timeout(250)
            got = _read_value(page, ref, inf)
            why = getattr(act, "LAST_COMBO", "") or ""
            if os.environ.get("APPLYBOT_DEBUG_PICK"):
                print(f"[combo] ok={ok} why={why[:300]}", flush=True)
            chips_now = act.selected_items(loc) if ok else []
            if ok and len(chips_now) and not any(choose.same_choice(c, value) or choose.match_option(value, [c]) for c in chips_now) \
                    and not act.PICKED_FALLBACK and not act._SOURCE_Q.search(act._wd_question(loc) or label or ""):   # "how did you hear" takes a stand-in
                # a multi-value box (skills) still holding only OTHER chips: the new value did not go in (form lab: "Machine Learning" was
                # reported "ok chose 'Python'" because Python was already there)
                return {"ok": False, "detail": f"the list did not take {value[:40]!r}; the box holds {chips_now[:6]} (it may not offer that value: skip it)"}
            if ok:
                return {"ok": True, "detail": f"chose {got[:60]!r}" if got else "chose a row" + (f" ({why[:80]})" if why else "")}
            if _late():
                return tp_first if tp_first else _timeout_result(value)
            tp = tp_first if tp_first is not None else (tree_pick(page, loc, ref, inf, value) if not act._wd_multi(loc) and tag != "button" else None)
            if tp and tp.get("ok"):
                return tp
            # the same fallbacks the old runner had (engine.Run.set_field): a fixed list through the page's own code, then the search ladder
            # (renamed places, shorter forms, the list's Other row for a REQUIRED field); a weak or tied match is never taken
            pick = ""
            try:
                if _late():
                    raise ValueError("the field's clock ran out")
                act.start_budget(30)
                if skills:
                    raise ValueError("a skill the list does not offer is skipped, never replaced")
                if not act._is_search_list(loc):
                    pick = act.js_pick(page, loc, value) or ""
                if not pick:
                    hint = str(((getattr(run, "profile", {}) or {}).get("personal") or {}).get("country") or "")
                    pick = act.choose_fallback(page, loc, value, hint=hint) or ""
            except Exception:  # noqa: BLE001
                pick = ""
            if pick:
                page.wait_for_timeout(250)
                got = _read_value(page, ref, inf)
                if got and not _shows(got, pick):   # read back: the click went somewhere else (a draft's old choice is still shown)
                    return {"ok": False, "detail": f"clicked {pick[:50]!r} but the field shows {got[:60]!r}: click the list, then click the option ref"}
                return {"ok": True, "detail": f"chose the list's own row {pick[:60]!r}" + (f" (shows {got[:40]!r})" if got else "")
                        + (" (a stand-in row: Other)" if act.PICKED_FALLBACK or "other" in pick.lower() else "")}
            if tp:   # the tree picker saw rows, none means the value: report THOSE rows (the page's own wording)
                return tp
            rows = [] if _late() else _options_offered(page, loc)
            _clear_leftover(page, loc, value)
            return {"ok": False, "detail": f"could not choose {value[:50]!r}" + (f" ({why[:160]})" if why else "")
                    + (f"; rows offered when opened: {rows}" if rows else "; the list showed no rows (try typing fewer letters or click it and pick an option ref)")}
        if inf.get("wd") in ("dateSectionMonth-input", "dateSectionYear-input", "dateSectionDay-input") or (role == "spinbutton" and re.fullmatch(r"\s*\d{1,4}\s*", value)):
            # one part of a split date (Workday Month / Year spin boxes): a full "MM/YYYY" goes through the Workday helper, a single number is typed
            # into THIS box like a person would (the helper alone refused "08": it wants month and year)
            if len(re.findall(r"\d+", value)) >= 2 and inf.get("wd") == "dateSectionMonth-input":
                ok = act._set_workday_date(page, loc, value)
            else:
                digits = re.sub(r"\D", "", value)
                act._scroll(loc)
                loc.evaluate("e => e.focus()")
                page.keyboard.press("Control+A")
                page.keyboard.type(digits, delay=110)
                page.wait_for_timeout(250)
                ok = re.sub(r"\D", "", _read_value(page, ref, inf)).lstrip("0") == digits.lstrip("0")
            got = _read_value(page, ref, inf)
            return {"ok": bool(ok), "detail": f"now shows {got[:20]!r}" if ok else f"typed {value!r} but the box shows {got[:20]!r}"}
        ok = act.set_text(page, loc, value)
        got = _read_value(page, ref, inf)
        if not got:   # Workday redraws a box after blur: the old element reads "" though the page shows the value; read the fresh tree
            got = _tree_value(page, ref, label)
        if _shows(got, value):
            bad = _field_error(loc)
            if bad and re.search(r"required|must have a value|cannot be (blank|empty)|enter a value", bad, re.I):
                # the box SHOWS the value but the page still calls it empty (Dec 5 Ensemble, Workday "Total Years of Experience" = 0): the page's
                # own code never heard it. Type it like a person (keys + Tab), then look again.
                try:
                    loc.click(timeout=3000)
                    page.keyboard.press("Control+A")
                    page.keyboard.press("Delete")
                    loc.press_sequentially(value, delay=60, timeout=8000)
                    page.keyboard.press("Tab")
                    page.wait_for_timeout(400)
                except Exception:  # noqa: BLE001
                    pass
                bad = _field_error(loc)
                if bad and re.search(r"required|must have a value|cannot be (blank|empty)|enter a value", bad, re.I) and re.fullmatch(r"0+(\.0+)?", value.strip()):
                    return {"ok": False, "detail": f"the page treats {value!r} as empty here ({bad[:80]}): it does not accept 0 in this box (use 1 if the question allows)"}
            return {"ok": True, "detail": f"now shows {got[:60]!r}"}
        if re.search(r"\d\.\d", value) and re.sub(r"\D", "", got) == re.sub(r"\D", "", value):
            return {"ok": False, "detail": f"typed {value!r} but the box keeps {got!r} (it drops the decimal point): give a whole number"}
        if ok and not got:
            return {"ok": False, "detail": f"typed {value[:40]!r} but the box reads empty now (the page redrew it): look at it again before moving on"}
        return {"ok": False, "detail": f"typed {value[:40]!r} but the box shows {got[:60]!r}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"error: {str(exc)[:120]}"}


def _tree_value(page, ref: str, label: str = "") -> str:
    """The value the browser's tree shows for this control now: by its ref, else (redrawn element, new ref) the ONE text box with the same name."""
    try:
        from . import observe
        nodes = observe.parse(observe.tree(page))
        nd = observe.by_ref(nodes).get(ref)
        if nd is None and label.strip():
            want = _norm(label.split("  ")[0] if "  " in label else label)
            same = [n for n in nodes if n.role in ("textbox", "searchbox", "spinbutton", "combobox") and n.name and _norm(n.name) and _norm(n.name) in want]
            nd = same[0] if len(same) == 1 else None
        return (nd.value or "").strip().strip('"') if nd else ""
    except Exception:  # noqa: BLE001
        return ""


_PICK_ONLY_Q = re.compile(r"country|state|province|nationality|citizenship|degree|qualification|gender|race|ethnic|veteran|disabilit|"
                         r"school|university|college|institution|field of study|major|discipline|how did you (hear|find)|source|currency|"
                         r"yes|no\b|authori[sz]|sponsor|relocat|notice|salary|years of experience|experience level", re.I)


def _strict_list_question(loc, value: str) -> bool:
    """Questions whose answer must be one of the page's own rows (a country, a degree, a yes/no...): typing free text there is wrong."""
    try:
        q = act._wd_question(loc) or loc.evaluate("e => (e.labels && e.labels[0] && e.labels[0].innerText) || e.getAttribute('aria-label') || ''") or ""
    except Exception:  # noqa: BLE001
        q = ""
    return bool(_PICK_ONLY_Q.search(q))


def _tree_options(page) -> list:
    """Option rows the BROWSER's accessibility tree shows right now (custom lists drawn in shadow DOM, portals, iframes: SmartRecruiters' spl-*
    components were invisible to the CSS-selector reader). Native <select> options (children of a combobox) are not rows of an open list."""
    from . import observe

    nodes = observe.parse(observe.tree(page))
    out = []
    for n in nodes:
        if n.role != "option" or not n.ref or not (n.name or n.value):
            continue
        # rows of a CLOSED dropdown are not an open list: a native <select> prints its options under its collapsed combobox, sometimes through a
        # listbox in between (Dec 5 DataArt: the phone-country select's 245 countries were read as the Location list's rows, every time)
        p, closed = n.parent, False
        while p >= 0:
            if nodes[p].role == "combobox":
                closed = "expanded" not in nodes[p].attrs
                break
            p = nodes[p].parent
        if closed:
            continue
        out.append(n)
    return out


_CATEGORY = re.compile(r"\s[›>»→]\s*$|\s\.\.\.$")   # a row that opens a sub-list ("Engineering ›")
_BACK = re.compile(r"^\W*(back|‹|<|←)\b|^\W*back\W*$", re.I)


def _search_categories(page, loc, value: str, forms: list, cats: list, t_end: float):
    """A nested list (categories first, the answer one level down): open each category, read its rows, return (rows, row) when one MEANS the
    value; otherwise go back. Form lab: 'Information Technology' sits under 'Engineering ›' and no picker looked inside (the model then
    clicked 'Computer Science' by hand)."""
    import time as _t
    for c in cats[:8]:
        if _t.time() > t_end:
            return None
        cname = c.name or c.value or ""
        try:
            fresh = {re.sub(r"\s+", " ", (n.name or n.value or "")).strip(): n for n in _tree_options(page)}
            cur = fresh.get(re.sub(r"\s+", " ", cname).strip())
            if cur is None:   # the list closed: open it again
                act.click(page, loc)
                page.wait_for_timeout(400)
                fresh = {re.sub(r"\s+", " ", (n.name or n.value or "")).strip(): n for n in _tree_options(page)}
                cur = fresh.get(re.sub(r"\s+", " ", cname).strip())
            if cur is None or not _click_row(page, cur.ref, cname):
                continue
            page.wait_for_timeout(450)
            sub = _tree_options(page)
            names = [(o.name or o.value) for o in sub]
            row = _pick_row(value, [n for n in names if not _BACK.search(n)]) or next(
                (r for f in forms for r in [_pick_row(f, [n for n in names if not _BACK.search(n)])] if r), "")
            if row:
                return sub, row
            back = next((o for o in sub if _BACK.search(o.name or o.value or "")), None)
            if back is not None:
                _click_row(page, back.ref, back.name or back.value or "")
                page.wait_for_timeout(350)
        except Exception:  # noqa: BLE001
            continue
    return None


def _own_rows(loc, opts: list) -> list:
    """Only the rows of the list THIS control opens (aria-controls / aria-owns names it): another field's list left open on the page is not
    this field's list (form lab: the College search popup was still open and its rows were read as Specialisation's options)."""
    if not opts:
        return opts
    try:
        mine = loc.evaluate("""e => { if (e.getAttribute('aria-expanded') === 'false') return 'closed';
            const vis = (o) => { const r = o.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
            const txt = (o) => (o.innerText || o.textContent || '').replace(/\\s+/g, ' ').trim();
            const id = e.getAttribute('aria-controls') || e.getAttribute('aria-owns');
            if (!id) {   // a listbox that holds its own rows (Google Forms): only those, never the chosen rows of the OTHER lists on the page
                if (e.getAttribute('role') === 'listbox') { const own = [...e.querySelectorAll('[role=option]')].filter(vis).map(txt); if (own.length) return own; }
                return null; }
            const l = e.ownerDocument.getElementById(id); if (!l) return null;
            return [...l.querySelectorAll('[role=option]')].map(o => (o.innerText || o.textContent || '').replace(/\\s+/g, ' ').trim()); }""", timeout=1500)
    except Exception:  # noqa: BLE001
        return opts
    if mine == "closed":   # this control says its own list is closed: whatever list is open belongs to another field
        return []
    if mine is None:
        return opts
    keep = set(mine)
    return [o for o in opts if re.sub(r"\s+", " ", (o.name or o.value or "")).strip() in keep]


def _close_list(page, loc=None) -> None:
    """Close an open suggestion list. Escape ONLY while a list is open: with nothing open, Escape goes to the page and closes the application
    dialog itself (Dec 5 DataArt: the form vanished after a failed Location pick; Nov 12 LinkedIn the same)."""
    try:
        open_ = bool(loc is not None and loc.evaluate("e => e.getAttribute('aria-expanded') === 'true'", timeout=1000))
    except Exception:  # noqa: BLE001
        open_ = False
    if not open_:
        open_ = bool(_tree_options(page))
    if open_:
        try:
            page.keyboard.press("Escape")
        except Exception:  # noqa: BLE001
            pass
    elif loc is not None:
        try:
            loc.blur()
        except Exception:  # noqa: BLE001
            pass


def _pick_row(value: str, names: list[str]) -> str:
    """The ONE row that means the value (strict matcher), or the one row that holds the value's code / number as a whole token ("+91")."""
    from . import choose

    pick = choose.match_option(value, names)
    if pick:
        return pick
    tok = value.strip()
    if re.fullmatch(r"\+?\d{1,4}", tok):
        hits = [x for x in names if re.search(r"(^|[^\d])" + re.escape(tok) + r"($|[^\d])", x)]
        if len(hits) == 1:
            return hits[0]
    return ""


_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]


def _month_year(value: str) -> tuple[int, int, int] | None:
    """(year, month, day) from '08/2026', '2026-08', '2026-08-01', 'Aug 2026', '01/08/2026' (day first when the first part > 12)."""
    v = str(value).strip()
    m = re.search(r"([A-Za-z]{3,})\.?\s+(\d{1,2},\s*)?(\d{4})", v)
    if m:
        mon = next((i + 1 for i, n in enumerate(_MONTHS) if n.startswith(m.group(1).lower()[:3])), 0)
        return (int(m.group(3)), mon, 1) if mon else None
    nums = [int(x) for x in re.findall(r"\d+", v)]
    if len(nums) == 2:
        y = next((n for n in nums if n > 31), None)
        mo = next((n for n in nums if n != y), None)
        return (y, mo, 1) if y and mo and 1 <= mo <= 12 else None
    if len(nums) >= 3:
        if nums[0] > 31:
            return nums[0], nums[1], nums[2]
        y = nums[2] if nums[2] > 31 else nums[0]
        a, b = nums[0], nums[1]
        d, mo = (a, b) if a > 12 else (b, a) if b > 12 else (a, b)   # ambiguous dd/mm vs mm/dd: Indian portals write day first
        return y, mo, d
    return None


def date_pick(run, loc, ref: str, value: str) -> dict | None:
    """A date box that opens a CALENDAR: open it, find which month it shows (its header, or the day cells' own names), step with its own
    Next / Previous month buttons to the wanted month, click the wanted day (a cell named with the full date, or the day number once the right
    month shows; never a disabled cell), read the box back. Month pickers (cells are months) are handled the same way.
    None = no calendar appeared (typing goes on). Form lab: the old picker knew only "December 19, 2026" cell names; a calendar naming its
    cells "Sat Dec 19 2026" (or just "19") was missed, the box got typed text the widget never took, and the model walked 10 months by hand."""
    from . import observe

    page = run.page
    ymd = _month_year(value)
    if not ymd:
        return None
    y, mo, d = ymd
    day_wanted = bool(re.search(r"\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\d{4}-\d{1,2}-\d{1,2}|[A-Za-z]{3,}\.?\s+\d{1,2},", str(value)))
    m3 = [m[:3] for m in _MONTHS]
    mon_rx = r"\b(" + "|".join(m3) + r")[a-z]*\.?\s+(\d{4})\b"

    def idx(yy: int, mm: int) -> int:
        return yy * 12 + mm

    def enabled(n) -> bool:
        return "disabled" not in n.attrs

    try:
        act.click(page, loc)
        page.wait_for_timeout(500)
        for _ in range(40):
            nodes = observe.parse(observe.tree(page))
            cells = [n for n in nodes if n.ref and n.role in ("gridcell", "button", "option", "cell") and n.name]
            # 1. a cell that names the whole date ("Sat Dec 19 2026", "December 19, 2026", "19 December 2026")
            def full(n) -> bool:
                t = n.name
                return bool(re.search(r"\b" + m3[mo - 1], t, re.I) and re.search(rf"\b{y}\b", t)
                            and (not day_wanted or re.search(rf"(?<!\d)0?{d}(?!\d)", re.sub(rf"\b{y}\b", " ", t))))
            want = [c for c in cells if enabled(c) and full(c)]
            # 2. the month the calendar shows: a header / live text, else the day cells' own names
            view = None
            for n in nodes:
                if n.role in ("button", "gridcell", "option", "cell"):
                    continue
                mm = re.search(mon_rx, f"{n.name} {n.value}", re.I)
                if mm:
                    view = (int(mm.group(2)), m3.index(mm.group(1)[:3].lower()) + 1)
                    break
            if view is None:
                seen = [(int(mm.group(2)), m3.index(mm.group(1)[:3].lower()) + 1) for c in cells for mm in [re.search(mon_rx, c.name, re.I)] if mm]
                if seen:
                    view = max(set(seen), key=seen.count)
            if not want and view == (y, mo):
                if day_wanted:
                    want = [c for c in cells if enabled(c) and c.role in ("gridcell", "button", "cell") and c.name.strip() in (str(d), f"{d:02d}")]
                else:   # a month picker on the right year: the month's own cell
                    want = [c for c in cells if enabled(c) and re.match(r"^" + m3[mo - 1], c.name.strip(), re.I)]
            if want:
                act.click(page, page.locator(f"aria-ref={want[0].ref}"))
                page.wait_for_timeout(500)
                got = _read_value(page, ref, {"tag": "input"})
                if str(y) in re.sub(r"\s", "", got) or re.search(m3[mo - 1], got, re.I):
                    return {"ok": True, "detail": f"picked {want[0].name[:40]!r} in the calendar (box shows {got[:30]!r})"}
                return {"ok": False, "detail": f"clicked {want[0].name[:40]!r} in the calendar but the box shows {got[:30]!r}"}
            if view is None:
                return None if _ == 0 else {"ok": False, "detail": "the calendar does not show which month it is on"}
            if view == (y, mo):
                return {"ok": False, "detail": f"the calendar shows the month but day {d} cannot be chosen (disabled or missing)"}
            step = "next" if idx(y, mo) > idx(*view) else "prev"
            far = abs(idx(y, mo) - idx(*view)) >= 12
            def nav_btn(kind: str):
                words = (r"next|forward|›|»|>|→" if step == "next" else r"prev(ious)?|back|‹|«|<|←")
                return next((n for n in nodes if n.ref and n.role == "button" and re.search(rf"({words})", n.name or "", re.I)
                             and re.search(kind, n.name or "", re.I) and enabled(n)), None)
            nav = (nav_btn("year") if far else None) or nav_btn("month") or nav_btn("")
            if nav is None:
                return {"ok": False, "detail": f"the calendar shows {_MONTHS[view[1] - 1]} {view[0]} and has no {step} button"}
            act.click(page, page.locator(f"aria-ref={nav.ref}"))
            page.wait_for_timeout(250)
    except Exception:  # noqa: BLE001
        return None
    return {"ok": False, "detail": "could not reach the wanted month in the calendar"}


def _search_term(value: str, hint: str) -> str:
    """What to type into a list's own search box: the value itself, except a bare dialling code ("+91"), which most pickers search by country
    name: then the candidate's country (hint)."""
    if re.fullmatch(r"\s*\+?\d{1,4}\s*", value or "") and hint:
        return hint
    return re.split(r"[,(]", value)[0].strip() or value


def _scroll_list(page, opts: list, value: str) -> list:
    """Scroll the open list (the element holding the rows) step by step, reading the tree each time, until a row means the value or the end."""
    from . import observe

    seen = {(o.name or o.value) for o in opts}
    last = opts
    try:
        first = page.locator(f"aria-ref={opts[0].ref}")
        for _ in range(25):
            moved = first.evaluate("""e => { for (let x = e.parentElement, i = 0; x && i < 6; x = x.parentElement, i++) {
                if (x.scrollHeight > x.clientHeight + 4) { const b = x.scrollTop; x.scrollTop = b + Math.max(200, x.clientHeight - 30); return x.scrollTop !== b; } } return false; }""")
            page.wait_for_timeout(250)
            cur = _tree_options(page)
            new = [o for o in cur if (o.name or o.value) not in seen]
            seen |= {(o.name or o.value) for o in cur}
            last = cur or last
            if _pick_row(value, [(o.name or o.value) for o in cur]):
                return cur
            if not moved and not new:
                break
            if cur:
                first = page.locator(f"aria-ref={cur[0].ref}")
    except Exception:  # noqa: BLE001
        pass
    return last


def _click_row(page, ref: str, row: str) -> bool:
    """Click ONE row of an open list so the click lands on THAT row. Virtualized lists (react-window, Workday) recycle their row elements while
    scrolling: the usual scroll-into-view before a click repainted the list and the mouse hit whatever row was then under it (Dec 5 'virtual'
    mock: 'Ahmedabad' clicked, 'Trichy' chosen). So: bring the row fully inside its list by scrolling only the LIST, re-find it BY ITS TEXT,
    check the element under the mouse is that row, then click without any further scrolling. False = the row could not be clicked safely."""
    want = re.sub(r"\s+", " ", row).strip()
    for _ in range(3):
        try:
            loc = page.locator(f"aria-ref={ref}")
            state = loc.evaluate("""(e, want) => {
                const t = (e.innerText || e.textContent || '').replace(/\\s+/g, ' ').trim();
                if (t !== want && !t.startsWith(want)) return 'text';
                for (let x = e.parentElement, i = 0; x && i < 6; x = x.parentElement, i++) {
                    if (x.scrollHeight > x.clientHeight + 4 && /(auto|scroll)/.test(getComputedStyle(x).overflowY)) {
                        const a = e.getBoundingClientRect(), b = x.getBoundingClientRect();
                        if (a.top >= b.top - 1 && a.bottom <= b.bottom + 1) break;
                        x.scrollTop += (a.top + a.height / 2) - (b.top + b.height / 2);   // centre the row inside the list
                        return 'moved';
                    }
                }
                const r = e.getBoundingClientRect();
                if (r.top < 0 || r.bottom > innerHeight) { e.scrollIntoView({block: 'center'}); return 'moved'; }
                const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                return (hit && (hit === e || e.contains(hit))) ? 'ready' : 'covered';
            }""", want)
        except Exception:  # noqa: BLE001
            state = "gone"
        if state == "ready":
            try:
                loc.click(timeout=3000, no_wait_after=True)
                return True
            except Exception:  # noqa: BLE001
                return False
        if state == "covered":
            return False
        # moved / recycled / gone: wait for the repaint and find the row again by its text in the fresh tree
        page.wait_for_timeout(300)
        nodes = [n for n in _tree_options(page) if re.sub(r"\s+", " ", (n.name or n.value or "")).strip() == want]
        if len(nodes) != 1:
            return False
        ref = nodes[0].ref
    return False


run_hint = ""   # the candidate's country, set by fill() for _search_term


def tree_pick(page, loc, ref: str, inf: dict, value: str) -> dict | None:
    """Choose in ANY list through the accessibility tree: open it (typing the value into a search box), read the rows the tree shows, click the
    one that means the value, read the field back. Tries the full value, then its first word. None = no row means it (rows reported)."""
    seen: list[str] = []
    typed_box = inf.get("tag") == "input" or inf.get("ce")
    from . import choose
    import time as _t
    t_end = min(_t.time() + 40, _fill_end or _t.time() + 40)   # one list, one clock: every query below shares it (Dec 5 DataArt: 310 s in here)
    try:
        forms = [f for f in choose.forms_for(value) if f and f != value][:3]
    except Exception:  # noqa: BLE001
        forms = []
    # a person opens the list and READS it first (Dec 5 Bosch: typing "B.E. Information Technology" filtered every row of "Qualification"
    # away); searches come after, for long lists
    queries = ([""] if typed_box else []) + [value] + ([value.split(",")[0].split("(")[0].strip()] if typed_box else []) \
        + ([f.split(",")[0] for f in forms] if typed_box else []) + ([value.split()[0]] if typed_box and " " in value else [])
    done = set()
    for q in queries:
        if q in done or (not q and not typed_box):
            continue
        if _t.time() > t_end:
            break
        done.add(q)
        try:
            act._scroll(loc)
            if typed_box:
                loc.click(timeout=3000)
                page.keyboard.press("Control+A")
                if q:
                    loc.press_sequentially(q, delay=15, timeout=8000)
                else:
                    page.keyboard.press("Delete")
                    page.keyboard.press("ArrowDown")   # many lists open on ArrowDown with nothing typed
            elif not _own_rows(loc, _tree_options(page)):
                # THIS control's list is not open (rows of OTHER lists do not count: Dec 5 Knowledgesprint Google Form, the closed lists
                # "Careers" / "1-7 Days" / "Yes" show their chosen row as an option, the job list was never opened and the draft's wrong job stayed)
                from . import observe
                before = {n.ref for n in observe.parse(observe.tree(page)) if n.ref}
                act.click(page, loc)
                page.wait_for_timeout(500)
                # a list that opens with its OWN search box (country-code pickers, long lists): type into that box like a person
                box = next((n for n in observe.parse(observe.tree(page)) if n.ref and n.ref not in before and n.role in ("searchbox", "textbox", "combobox")), None)
                if box is not None:
                    try:
                        sb = page.locator(f"aria-ref={box.ref}")
                        sb.click(timeout=2000)
                        sb.press_sequentially(_search_term(value, run_hint), delay=20, timeout=6000)
                        page.wait_for_timeout(600)
                    except Exception:  # noqa: BLE001
                        pass
            opts = []
            for _ in range(10):
                page.wait_for_timeout(200)
                opts = _own_rows(loc, _tree_options(page))
                if opts:
                    break
            if opts and not typed_box and not _pick_row(value, [(o.name or o.value) for o in opts]):
                opts = _scroll_list(page, opts, value)   # a long list draws only some rows: scroll it while reading
            if not opts and typed_box:   # some search lists answer only on Enter
                page.keyboard.press("Enter")
                page.wait_for_timeout(700)
                opts = _tree_options(page)
            names = [(o.name or o.value) for o in opts]
            seen = names or seen
            if os.environ.get("APPLYBOT_DEBUG_PICK"):
                print(f"[pick] q={q!r} rows={len(names)} first={names[:4]}", flush=True)
            row = _pick_row(value, names) or next((r for f in forms for r in [_pick_row(f, names)] if r), "")
            if not row and any(_CATEGORY.search(n) for n in names):
                found = _search_categories(page, loc, value, forms, [o for o in opts if _CATEGORY.search(o.name or o.value or "")], t_end)
                if found:
                    opts, row = found
                    seen = [row]
            if not row:
                continue
            o = next(o for o in opts if (o.name or o.value) == row)
            if not _click_row(page, o.ref, row):
                if os.environ.get("APPLYBOT_DEBUG_PICK"):
                    print(f"[pick] click on {row!r} refused", flush=True)
                continue
            page.wait_for_timeout(400)
            got = _read_value(page, ref, inf)
            if not got or re.match(r"^(select|choose|please)", got, re.I):
                # the control shows its choice somewhere the DOM read misses (a picker button's inner label, an aria value): ask the tree
                from . import observe
                nd = observe.by_ref(observe.parse(observe.tree(page))).get(ref)
                tv = f"{(nd.value if nd else '')} {(nd.name if nd else '')}"
                key = re.findall(r"\+?\d{2,4}|[A-Za-z]{3,}", row)
                if nd and key and any(k.lower() in tv.lower() for k in key) and not _tree_options(page):
                    got = (nd.value or row)
            if got and not re.match(r"^(select|choose|please)", got, re.I):
                if _shows(got, row) or choose.same_choice(got, row):
                    return {"ok": True, "detail": f"chose {row[:60]!r}"}
                # the field holds ANOTHER row than the one clicked (recycled list rows, a click that landed elsewhere): never "ok"
                return {"ok": False, "detail": f"clicked {row[:60]!r} but the field shows {got[:60]!r}: the choice did not stick (fill again)"}
        except Exception as exc:  # noqa: BLE001
            if os.environ.get("APPLYBOT_DEBUG_PICK"):
                print(f"[pick] q={q!r} error: {str(exc)[:200]}", flush=True)
            continue
    _close_list(page, loc)
    if seen:
        return {"ok": False, "detail": f"no row means {value[:50]!r}; rows offered: {seen[:30]} (fill again with one of these exact texts if one is right)"}
    return None


def _type_with_suggestions(page, loc, ref: str, inf: dict, value: str) -> dict | None:
    """Type the value into an editable suggestion box. If a suggestion row MEANS the value (choose.match_option) it is clicked; otherwise the
    suggestions are closed and the box must still hold the typed text. None = the box refused free text (the list caller takes over)."""
    from . import choose

    try:
        # the full value first, then its shorter forms ("Bangalore, Karnataka, India" -> "Bangalore"): many location boxes suggest nothing for
        # the long text but list the city for its name (Dec 5 DataArt). A row is taken only when it MEANS the value (strict matcher, cut forms
        # may not bring another place).
        try:
            forms = [f for f in choose.forms_for(value) if choose.norm(f) != choose.norm(value)][:3]
        except Exception:  # noqa: BLE001
            forms = []
        offered: list[str] = []
        for q in [value] + forms:
            if _late():
                break
            act._scroll(loc)
            loc.click(timeout=3000)
            page.keyboard.press("Control+A")
            loc.press_sequentially(q, delay=12, timeout=10000)
            rows: list = []
            for _ in range(10):
                page.wait_for_timeout(200)
                rows = _own_rows(loc, _tree_options(page))
                if rows:
                    break
            if not rows and (inf.get("role") == "combobox" or inf.get("auto") in ("list", "both")):
                # some search boxes search only on Enter (Workday-style typeaheads; form lab 'Specialisation'): Enter in a COMBOBOX starts its
                # search (a plain text box is never sent Enter: that could submit the form)
                page.keyboard.press("Enter")
                for _ in range(6):
                    page.wait_for_timeout(250)
                    rows = _own_rows(loc, _tree_options(page))
                    if rows:
                        break
            names = [(o.name or o.value) for o in rows]
            offered = names or offered
            pick = choose.match_option(value, names) if names else ""
            if pick:
                o = next(o for o in rows if (o.name or o.value) == pick)
                if _click_row(page, o.ref, pick):
                    page.wait_for_timeout(300)
                    got = _read_value(page, ref, inf)
                    if got:
                        return {"ok": True, "detail": f"chose the suggestion {pick[:60]!r}"}
            if not forms:
                break
        if _pick_only_box(loc):   # "Choose from list": typed text is not an answer here (the page said "This field is required" on Send)
            _close_list(page, loc)
            if not offered:   # it never showed a list to us: let the other pickers (open it with a click, read its rows) try
                return None
            return {"ok": False, "detail": f"this box only takes a row of its list and none means {value[:50]!r}"
                    + (f"; rows offered: {offered[:25]} (fill again with one of these exact texts if one is right)" if offered else
                       "; it suggested nothing for the value or its short forms (try one word, e.g. the city)")}
        if choose.norm(_read_value(page, ref, inf)) != choose.norm(value):   # a shorter form is in the box: put the full value back
            loc.click(timeout=3000)
            page.keyboard.press("Control+A")
            loc.press_sequentially(value, delay=12, timeout=10000)
        _close_list(page, loc)
        page.wait_for_timeout(150)
        try:
            loc.blur()
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(300)
        got = _read_value(page, ref, inf)
        if _shows(got, value):
            bad = _field_error(loc)
            if bad:   # the page refused the typed text: not an answer
                return {"ok": False, "detail": f"typed {value[:40]!r} but the page says: {bad[:120]}" + (f"; rows offered: {offered[:25]}" if offered else "")}
            return {"ok": True, "detail": f"typed {got[:60]!r} (no suggestion was the same; the box keeps typed text)"}
    except Exception:  # noqa: BLE001
        pass
    return None


_PICK_ONLY_JS = """e => {
  const ph = (e.getAttribute('placeholder') || '') + ' ' + (e.getAttribute('aria-placeholder') || '');
  let near = '';
  for (let a = e.parentElement, i = 0; a && i < 3; a = a.parentElement, i++) {
    for (const c of a.childNodes) { const t = (c.nodeType === 3 ? c.textContent : (c.contains && !c.contains(e) && c.querySelector && !c.querySelector('input,textarea,select') ? (c.innerText || '') : '')) || '';
      if (t.trim().length < 40) near += ' ' + t; }
  }
  return /\\b(choose|select|pick)\\b[^.]{0,20}\\b(from|one|an? option|list)\\b|^\\s*(choose|select|pick)\\b/i.test(ph + ' ' + near);
}"""


def _pick_only_box(loc) -> bool:
    """A combobox that says "Choose from list" / "Select one" / "Select..." (placeholder or the text drawn over it) takes only its own rows."""
    try:
        return bool(loc.evaluate(_PICK_ONLY_JS, timeout=1500))
    except Exception:  # noqa: BLE001
        return False


def _field_error(loc) -> str:
    """The page's own complaint about this control (aria-invalid + its error text, or the error line in its form block); '' = none."""
    try:
        from . import observe
        ex = loc.evaluate(observe._ENRICH_JS, timeout=1500) or {}
        return str(ex.get("err") or ("marked invalid" if ex.get("inv") else ""))
    except Exception:  # noqa: BLE001
        return ""


def check(run, ref: str, value: str) -> dict:
    page = run.page
    loc = _loc(page, ref)
    inf = info(page, ref)
    if not inf:
        return {"ok": False, "detail": f"[{ref}] is not on the page any more"}
    want = str(value).strip().lower() not in ("false", "no", "0", "unchecked", "off")
    try:
        if inf.get("type") == "radio" or inf.get("role") == "radio":
            if not want:
                return {"ok": False, "detail": "a radio button cannot be un-ticked: click the other option instead"}
            act.click(page, loc)
            page.wait_for_timeout(200)
            on = loc.evaluate("e => !!(e.checked || e.getAttribute('aria-checked') === 'true')", timeout=1500)
            return {"ok": bool(on), "detail": "selected" if on else "clicked but it does not show as selected"}
        ok = act.set_checkbox(page, loc, want)
        on = loc.evaluate("e => !!(e.checked || e.getAttribute('aria-checked') === 'true')", timeout=1500)
        return {"ok": on == want, "detail": ("ticked" if on else "not ticked") + ("" if ok else " (the box resisted)")}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"error: {str(exc)[:120]}"}


def gate(run, name: str, inf: dict, empty_required: list[str]) -> dict | None:
    """The only refusals. Returns None when the click may go ahead, {"ok": False, ...} when refused, {"final": ...} when the run ends here."""
    text = (name or inf.get("text") or "").strip()
    if NEVER.search(text) or SOCIAL_ONLY.match(text):
        return {"ok": False, "detail": f"'{text[:40]}' is never pressed (sign-in with other accounts, sign-out, withdraw, drafts are handled by the system or not allowed)"}
    from .plan import INFO_LINK
    if inf.get("tag") == "a" and re.search(INFO_LINK, text, re.I) and not re.search(r"apply|next|continue|submit", text, re.I):
        return {"ok": False, "detail": f"'{text[:40]}' is an information link (opens a document), not part of applying"}
    if SUBMIT_ONLY.match(text) or (FINAL_RX.match(text) and getattr(run, "seen_job", False) and _in_form_page(run)):
        if empty_required:
            return {"ok": False, "detail": "required fields are still empty: " + ", ".join(empty_required[:6]) + " (fill them first)"}
        snap = getattr(run, "_cur_page_snap", None)
        if snap is not None and getattr(run, "seen_job", False) and not run._same_job(snap):
            return {"final": ("needs_you", f"Stuck: this page is not the job '{run.job.get('title', '')[:60]}' (it shows another posting): not submitting")}
        if run.dry and (SUBMIT_ONLY.match(text) or _in_form_page(run)):
            run.log(f"DRY RUN: not pressing '{text}'")
            run.dry_blocked = True
            return {"final": ("needs_you", "DRY RUN: everything filled, stopped before the final Submit")}
    return None


_BEHIND_JS = """e => {
  const vis = d => { const r = d.getBoundingClientRect(); return r.width > 40 && r.height > 40 && getComputedStyle(d).visibility !== 'hidden'; };
  const dlg = [...document.querySelectorAll('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]')]
      .filter(d => vis(d) && d.querySelector('input:not([type=hidden]),textarea,select,[role=combobox],[role=textbox]'));
  const within = (outer, x) => { for (let n = x; n; n = n.parentNode || n.host) { if (n === outer) return true; } return false; };   // crosses shadow roots
  if (!dlg.length || dlg.some(d => within(d, e))) return false;
  e.scrollIntoView({block: 'center'});
  const r = e.getBoundingClientRect();
  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  return !(hit && (within(e, hit) || within(hit, e)));   // covered (by the dialog or its backdrop) = behind it; a side widget the user can reach is not
}"""


def _behind_open_form(loc) -> bool:
    try:
        return bool(loc.evaluate(_BEHIND_JS, timeout=2000))
    except Exception:  # noqa: BLE001
        return False


def _in_form_page(run) -> bool:
    snap = getattr(run, "_cur_page_snap", None) or {}
    return len([f for f in snap.get("fields", []) if f.get("kind") not in ("checkbox",)]) >= 2


def click(run, ref: str, name: str, empty_required: list[str]) -> dict:
    page = run.page
    loc = _loc(page, ref)
    inf = info(page, ref)
    if not inf:
        return {"ok": False, "detail": f"[{ref}] is not on the page any more"}
    if inf.get("disabled"):
        return {"ok": False, "detail": f"'{name[:40]}' is disabled (something required is missing or a choice must be made first)"}
    g = gate(run, name, inf, empty_required)
    if g:
        return g
    if _behind_open_form(loc):
        # Dec 5 DataArt: with the application dialog open the model pressed "Apply for the job" BEHIND it; the fallback DOM click went through,
        # the dialog closed and every answer was typed again (3x). The page behind a form dialog is not part of this step.
        return {"ok": False, "detail": f"'{name[:40]}' is behind the open application dialog: use the dialog's own fields and buttons"}
    key = f"{page.url.split('?')[0][:80]}|{_norm(name)}"
    run.clicks[key] = run.clicks.get(key, 0) + 1
    url0 = page.url
    pages0 = len(run.ctx.pages)
    # a click that opens the system file chooser IS an upload: answer it with the resume (cover letter when the button says so). Form lab:
    # the model CLICKED "Upload resume" (instead of the upload tool), the chooser opened, nothing was attached, the run got stuck.
    chooser: list = []

    def _on_chooser(fc) -> None:
        try:
            path = (getattr(run, "cover_letter", "") if re.search(r"cover", name or "", re.I) else "") or run.resume
            fc.set_files(path)
            chooser.append(path)
        except Exception:  # noqa: BLE001
            pass

    page.on("filechooser", _on_chooser)
    try:
        ok = act.click(page, loc)
        if ok:
            page.wait_for_timeout(300)
    finally:
        try:
            page.remove_listener("filechooser", _on_chooser)
        except Exception:  # noqa: BLE001
            pass
    if not ok:
        return {"ok": False, "detail": f"could not click '{name[:40]}' (covered or not clickable)"}
    if chooser:
        run.log(f"click opened a file chooser: attached {os.path.basename(chooser[0])}")
        return {"ok": True, "detail": f"clicked; it opened a file chooser and the {'cover letter' if 'cover' in chooser[0].lower() else 'resume'} was attached"}
    run.log(f"click '{name[:60]}'")
    run._act = f"click {name.strip().lower()[:60]}"
    try:
        page.wait_for_timeout(700)
    except Exception:  # noqa: BLE001
        pass
    moved = []
    if page.url != url0:
        moved.append("the address changed")
    if len(run.ctx.pages) > pages0:
        moved.append("a new tab opened")
    return {"ok": True, "detail": "clicked" + (f" ({', '.join(moved)})" if moved else "")}


def upload(run, ref: str, which: str) -> dict:
    page = run.page
    which = (which or "resume").lower()
    if "cover" in which:
        path = getattr(run, "cover_letter", "") or ""
        if not path:
            return {"ok": False, "detail": "no cover letter file exists; leave an optional cover-letter slot empty (a required one: upload the resume there)"}
    else:
        path = run.resume
    loc = _loc(page, ref)
    inf = info(page, ref)
    if not inf:
        return {"ok": False, "detail": f"[{ref}] is not on the page any more"}
    import os

    stem = re.sub(r"[^a-z0-9]+", " ", os.path.splitext(os.path.basename(path))[0].lower()).strip()
    try:
        if inf.get("type") == "file":
            loc.set_input_files(path, timeout=8000)
        else:   # a visible "Upload / Attach / Select file" button: press it like a person and answer the file chooser
            with page.expect_file_chooser(timeout=6000) as fc:
                act.click(page, loc)
            fc.value.set_files(path)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"this element did not take a file ({str(exc)[:80]}); use the file input or its own Upload/Attach button"}
    for _ in range(30):   # up to ~12 s: SmartRecruiters showed the file after ~7 s (Dec 5 Bosch: reported as failed, the file was there)
        page.wait_for_timeout(400)
        if act.accept_upload_confirm(page):
            page.wait_for_timeout(800)
        seen = act.upload_seen(page, loc, stem)
        if not seen:
            try:   # the page lists the file under ANOTHER name (its own rename) with a delete / remove button next to it
                if page.get_by_role("button", name=re.compile(r"(delete|remove)( file)?\s+\S*(resume|cv|" + re.escape(stem.split(" ")[0]) + r")", re.I)).count():
                    seen = "name"
            except Exception:  # noqa: BLE001
                pass
        if seen in ("name", "kept"):
            run._uploaded = getattr(run, "_uploaded", set()) | {ref}
            run.log(f"{'cover letter' if 'cover' in which else 'resume'} uploaded ({seen})")
            return {"ok": True, "detail": f"the page shows the file ({seen})"}
        if seen == "busy":
            continue
    return {"ok": False, "detail": "the page shows no sign of the file after 6 s"}


_KEY_NAMES = {"enter": "Enter", "return": "Enter", "escape": "Escape", "esc": "Escape", "tab": "Tab", "shifttab": "Shift+Tab", "down": "ArrowDown",
              "arrowdown": "ArrowDown", "up": "ArrowUp", "arrowup": "ArrowUp", "left": "ArrowLeft", "arrowleft": "ArrowLeft", "right": "ArrowRight",
              "arrowright": "ArrowRight", "space": " ", "spacebar": " ", "backspace": "Backspace", "delete": "Delete", "del": "Delete", "home": "Home",
              "end": "End", "pageup": "PageUp", "pagedown": "PageDown", "selectall": "Control+A", "ctrla": "Control+A"}


def key(run, ref: str, value: str) -> dict:
    """Keyboard, like a person: any key or combination ("ArrowDown", "Home", "Shift+Tab", "Control+A"), a repeat ("ArrowDown x5", at most 15),
    or typing WITHOUT clearing ("type:Pu": jump-typing inside an open list). Escape is refused while an application dialog is open and no list is
    (it would close the whole form: Dec 5 DataArt)."""
    page = run.page
    raw = str(value or "").strip() or "Enter"
    try:
        if ref:
            _loc(page, ref).focus(timeout=2500)
        if raw.lower().startswith("type:"):
            text = raw[5:]
            page.keyboard.type(text, delay=60)
            page.wait_for_timeout(400)
            return {"ok": True, "detail": f"typed {text[:40]!r}"}
        m = re.match(r"^(.*?)\s*[x×*]\s*(\d{1,2})$", raw)
        name, times = (m.group(1), min(int(m.group(2)), 15)) if m else (raw, 1)
        k = _KEY_NAMES.get(re.sub(r"[\s_+-]", "", name.lower()), name)
        if k == "Escape" and not _tree_options(page):
            try:
                if page.evaluate(_FORM_DIALOG_OPEN_JS):
                    return {"ok": False, "detail": "Escape refused: an application dialog is open and no list is; Escape would close the whole form"}
            except Exception:  # noqa: BLE001
                pass
        for _ in range(times):
            page.keyboard.press(k)
            page.wait_for_timeout(120 if times > 1 else 0)
        page.wait_for_timeout(400)
        return {"ok": True, "detail": f"pressed {k}" + (f" x{times}" if times > 1 else "")}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"error: {str(exc)[:100]}"}


_FORM_DIALOG_OPEN_JS = """() => [...document.querySelectorAll('dialog[open],[role=dialog],[aria-modal=true]')].some(d => {
  const r = d.getBoundingClientRect(); return r.width > 40 && r.height > 40 && d.querySelector('input:not([type=hidden]),textarea,select,[role=combobox]'); })"""


def scroll(run, ref: str, value: str) -> dict:
    """With a ref: scroll INSIDE that element (an open list that draws only some rows) and bring it into view; without: the page."""
    page = run.page
    dy = -500 if str(value).lower().startswith("up") else 500
    try:
        if ref:
            loc = _loc(page, ref)
            act._scroll(loc)
            moved = loc.evaluate("""(e, dy) => { let x = e; for (let i = 0; i < 6 && x; i++, x = x.parentElement) {
                    if (x.scrollHeight > x.clientHeight + 4) { const b = x.scrollTop; x.scrollTop = b + dy; if (x.scrollTop !== b) return true; } } return false; }""", dy)
            if not moved:
                bb = loc.bounding_box(timeout=1500)
                if bb:
                    page.mouse.move(bb["x"] + bb["width"] / 2, bb["y"] + min(bb["height"] / 2, 40))
                page.mouse.wheel(0, dy)
        else:
            page.mouse.wheel(0, dy)
        page.wait_for_timeout(300)
        return {"ok": True, "detail": "scrolled"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"error: {str(exc)[:100]}"}


def wait(run, value: str) -> dict:
    try:
        s = min(max(float(re.sub(r"[^\d.]", "", str(value)) or 3), 1), 10)
    except ValueError:
        s = 3
    t = time.time()
    from .understand import wait_ready

    try:
        wait_ready(run.page, int(s * 1000))
    except Exception:  # noqa: BLE001
        pass
    left = s - (time.time() - t)
    if left > 0:
        run.page.wait_for_timeout(int(left * 1000))
    return {"ok": True, "detail": f"waited {s:.0f} s"}
