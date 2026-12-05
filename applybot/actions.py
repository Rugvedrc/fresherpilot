"""Doing things on the page with real input (Playwright sends trusted mouse / keyboard events), with fallbacks for stubborn widgets."""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from . import choose
from .answerbank import alias_match
from .snap import locate

OPTION_SEL = ("[role=option], [role=listbox] li, ul[role=listbox] > *, [data-automation-id=promptOption], [data-automation-id*=menuItem i], "
              ".select2-results__option, .Select-option, [class*=option i][role], li[class*=option i], div[class*=menu] [class*=option i], mat-option, .ant-select-item-option, .dropdown-menu li")


_LIST_OPEN_JS = """() => {
  const vis = x => { const r = x.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(x).visibility !== 'hidden'; };
  return [...document.querySelectorAll('[role=listbox],[role=option],[role=menu],[role=combobox][aria-expanded=true],[aria-haspopup][aria-expanded=true]')].some(x => x.tagName !== 'SELECT' && vis(x));
}"""


def esc(page) -> None:
    """Escape closes an OPEN list. With nothing open it reaches the page and closes the application dialog itself (Dec 5 DataArt, Nov 12
    LinkedIn): so it is pressed only while a list / menu is visibly open."""
    try:
        if page.evaluate(_LIST_OPEN_JS):
            page.keyboard.press("Escape")
    except Exception:  # noqa: BLE001
        pass


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+#.%@ ]+", " ", unicodedata.normalize('NFKD', (t or "")).encode('ascii', 'ignore').decode().lower())).strip()


def _scroll(loc) -> None:
    """Bring the element to the MIDDLE of the screen: at the edge, fixed headers / footers (Workday's pageFooter) sit on top of it and swallow the click."""
    try:
        loc.scroll_into_view_if_needed(timeout=3000)
    except Exception:  # noqa: BLE001
        pass
    try:
        loc.evaluate("e => e.scrollIntoView({block: 'center', inline: 'nearest'})")
    except Exception:  # noqa: BLE001
        pass


def click(page, loc) -> bool:
    """Real click; scrolls into view, waits for it to be enabled, falls back to force and then to a DOM click."""
    _scroll(loc)
    for attempt in (0, 1, 2):
        try:
            if attempt == 0:
                loc.click(timeout=4000)
            elif attempt == 1:
                loc.click(timeout=3000, force=True)
            else:
                loc.evaluate("e => e.click()")
            return True
        except Exception:  # noqa: BLE001
            page.wait_for_timeout(200)
    return False


def _read(loc) -> str:
    try:
        return (loc.input_value(timeout=1500) or "").strip()
    except Exception:  # noqa: BLE001
        try:
            return (loc.inner_text(timeout=1500) or "").strip()
        except Exception:  # noqa: BLE001
            return ""


def _set_workday_date(page, loc, value: str) -> bool:
    """Workday dates are spin buttons (Month, Year) with a drawn "MM / YYYY" on top: focus the Month box and type the digits, it jumps to Year by itself."""
    nums = re.findall(r"\d+", str(value))
    if len(nums) >= 3:        # 2026-08-01 / 01/08/2026: year first or day first
        y = next((n for n in nums if len(n) == 4), nums[-1])
        rest = [n for n in nums if n != y]
        m = rest[1] if (len(rest) > 1 and len(nums[0]) == 2 and int(nums[0]) > 12) else rest[0]
    elif len(nums) == 2:
        y = next((n for n in nums if len(n) == 4), nums[1])
        m = next(n for n in nums if n != y)
    else:
        return False
    mm = f"{int(m):02d}"
    wrap_js = "e => [...(e.closest('[data-automation-id*=dateInputWrapper],[data-automation-id*=formField]') || e.parentElement).querySelectorAll('input[role=spinbutton]')].map(i => i.value)"
    for _ in range(2):
        try:
            year = loc.locator("xpath=ancestor::*[contains(@data-automation-id,'dateInputWrapper') or contains(@data-automation-id,'formField')][1]//input[@data-automation-id='dateSectionYear-input']").first
            # Month first, then the Year box on its own (typing "082026" in one go made Workday push the last month digit into the year)
            loc.evaluate("e => e.focus()")
            page.keyboard.press("Control+A")
            page.keyboard.type(mm, delay=120)
            page.wait_for_timeout(200)
            year.evaluate("e => e.focus()")
            page.keyboard.press("Control+A")
            page.keyboard.type(y, delay=120)
            page.wait_for_timeout(250)
            vals = loc.evaluate(wrap_js)
            if len(vals) >= 2 and re.sub(r"\D", "", vals[0] or "").lstrip("0") == mm.lstrip("0") and re.sub(r"\D", "", vals[-1] or "") == y:
                page.keyboard.press("Tab")
                return True
        except Exception:  # noqa: BLE001
            pass
    return False


def set_text(page, loc, value: str) -> bool:
    """fill() first; if the page did not keep the value (masked / React inputs) retype it key by key; last resort: events through JS."""
    _scroll(loc)
    try:
        if loc.get_attribute("data-automation-id", timeout=1500) == "dateSectionMonth-input":
            return _set_workday_date(page, loc, value)
    except Exception:  # noqa: BLE001
        pass
    for attempt in (0, 1, 2):
        try:
            if attempt == 0:
                loc.fill(value, timeout=4000)
            elif attempt == 1:
                loc.click(timeout=3000)
                page.keyboard.press("Control+A")
                page.keyboard.press("Delete")
                loc.press_sequentially(value, delay=12, timeout=8000)
            else:
                loc.evaluate("""(e, v) => { const d = Object.getOwnPropertyDescriptor(e.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype, 'value');
                    e.focus(); d.set.call(e, v); e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true})); e.blur(); }""", value)
            got = _read(loc)
            if not got and attempt == 0:
                try:
                    gone = not loc.evaluate("e => e.isConnected", timeout=1000)
                except Exception:  # noqa: BLE001
                    gone = True
                if gone:   # Workday redraws a box right after typing: the old element is gone, the new one holds the text (the caller reads it
                    return True   # fresh from the page tree). Retrying here cost ~12 s per field (Dec 5 Amadeus: 18 s per text box).
            same_digits = (re.sub(r"\D", "", value) and re.sub(r"\D", "", got) == re.sub(r"\D", "", value)
                           and bool(re.search(r"\d\.\d", value)) == bool(re.search(r"\d\.\d", got)))   # "067" is not "0.67" (Dec 5 Ensemble)
            if _norm(got) == _norm(value) or same_digits:
                try:
                    loc.blur()
                except Exception:  # noqa: BLE001
                    pass
                return True
        except Exception:  # noqa: BLE001
            pass
    return False


def set_select(page, loc, value: str) -> bool:
    _scroll(loc)
    try:   # options filled in by script a moment after the page (phone country codes, dependent lists): only the placeholder is there at first
        for _ in range(16):
            if (loc.evaluate("e => Array.from(e.options).filter(o => o.value !== '' && !/^(select|choose|please)/i.test(o.textContent.trim())).length") or 0) > 0:
                break
            page.wait_for_timeout(250)
    except Exception:  # noqa: BLE001
        pass
    for kw in ({"label": value}, {"value": value}):
        try:
            loc.select_option(timeout=3000, **kw)
            return True
        except Exception:  # noqa: BLE001
            continue
    try:   # case / whitespace differences
        opts = loc.evaluate("e => Array.from(e.options).map(o => [o.value, o.textContent])")
        for v, t in opts:
            if _norm(t) == _norm(value):
                loc.select_option(value=v, timeout=3000)
                return True
    except Exception:  # noqa: BLE001
        pass
    try:   # the answer is a shorter / looser wording of ONE option ("Job Posting Site" -> "Job Posting Site (e.g., Indeed)"; Nov 18, Cisco)
        opts = loc.evaluate("e => Array.from(e.options).filter(o => o.value !== '').map(o => [o.value, o.textContent])")
        texts = [t.strip() for _, t in opts]
        pref = [t for t in texts if len(_norm(value)) >= 6 and _norm(t).startswith(_norm(value))]   # a TRUNCATED copy of one option
        pick = (pref[0] if len(set(pref)) == 1 else "") or best_option(texts, value) or alias_match(value, texts) or unique_overlap(texts, value)
        if pick:
            v = next(v for v, t in opts if t.strip() == pick)
            loc.select_option(value=v, timeout=3000)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def set_checkbox(page, loc, want: bool) -> bool:
    _scroll(loc)
    try:
        loc.set_checked(want, timeout=3000, force=True)
        return True
    except Exception:  # noqa: BLE001
        pass
    try:   # custom checkbox: click it (or its label) until the state matches
        for _ in range(2):
            now = loc.evaluate("e => e.checked === true || e.getAttribute('aria-checked') === 'true'")
            if now == want:
                return True
            click(page, loc)
            page.wait_for_timeout(150)
        return loc.evaluate("e => e.checked === true || e.getAttribute('aria-checked') === 'true'") == want
    except Exception:  # noqa: BLE001
        return False


def choose_radio(page, snap: dict, field: dict[str, Any], value: str) -> bool:
    from .answers import match_option
    opt = match_option(value, field["options"])
    if not opt:
        return False
    i = field["options"].index(opt)
    loc = locate(snap, field["opt_ids"][i])
    _scroll(loc)
    try:
        loc.check(timeout=3000, force=True)
        return True
    except Exception:  # noqa: BLE001
        pass
    try:   # the visible thing is often the label / a styled span
        loc.evaluate("e => (e.labels && e.labels[0] ? e.labels[0] : e.parentElement).click()")
        return True
    except Exception:  # noqa: BLE001
        return click(page, loc)


def _lists_open(page) -> bool:
    try:
        return bool(page.evaluate("""(sel) => Array.from(document.querySelectorAll(sel)).some((e) => { const q = e.getBoundingClientRect(), cs = getComputedStyle(e);
            return q.width > 2 && q.height > 2 && cs.visibility !== 'hidden' && cs.display !== 'none' && (e.innerText || '').trim(); })""", OPTION_SEL))
    except Exception:  # noqa: BLE001
        return False


def close_open_lists(page) -> None:
    """Close every open dropdown list and WAIT until none is visible, before the next dropdown is opened. Workday leaves the earlier list in the page
    for a moment (and Escape is not instant): reading options right after a click then returned the PREVIOUS dropdown's list (CBA, Nov 19: "highest
    education" got Yes/No, the work-eligibility question got the partner companies). Same rule as the open-source Workday autofills (close, wait, open, take the NEW list)."""
    for _ in range(3):
        if not _lists_open(page):
            return
        try:
            esc(page)
        except Exception:  # noqa: BLE001
            return
        for _ in range(15):
            page.wait_for_timeout(100)
            if not _lists_open(page):
                return


def visible_options(page, near=None) -> list[tuple[Any, str]]:
    """(locator, text) of the options of the dropdown that is open now: ONE page call reads every candidate (a per-element loop took minutes on Workday).
    Pages like Workday keep OLD lists in the DOM (off screen): with near=<the control> only options on the screen and beside that control count."""
    try:
        box = None
        ctrl = ""
        if near is not None:
            try:
                box = near.bounding_box(timeout=1500)
            except Exception:  # noqa: BLE001
                box = None
            if not box:
                return []
        rows = page.evaluate("""([sel, b]) => { const els = Array.from(document.querySelectorAll(sel)); const cand = [];
            for (let i = 0; i < els.length && cand.length < 400; i++) {
                const e = els[i], q = e.getBoundingClientRect();
                if (q.width < 2 || q.height < 2) continue;
                const cs = getComputedStyle(e); if (cs.visibility === 'hidden' || cs.display === 'none') continue;
                if (b) {
                    if (q.bottom < 0 || q.top > innerHeight) continue;
                    if (q.top < b.y - 480 || q.top > b.y + b.height + 480) continue;
                    if (q.right < b.x - 40 || q.left > b.x + b.width + 260) continue;
                }
                const t = (e.innerText || '').trim(); if (t) cand.push([i, t, e]);
            }
            if (!b || !cand.length) return cand.slice(0, 150).map((c) => [c[0], c[1]]);
            // Pages like Workday keep the lists of EARLIER dropdowns in the DOM (still "visible"): the options of the list that was just opened are
            // the ones of the ONE list (listbox) nearest to the clicked control. Group the candidates by list and keep the nearest group.
            const groups = new Map();
            for (const c of cand) { const g = c[2].closest('[role=listbox],ul,[data-automation-id=activeListContainer]') || c[2].parentElement; if (!groups.has(g)) groups.set(g, []); groups.get(g).push(c); }
            let best = null, bd = 1e9;
            for (const [g, cs] of groups) {
                const r = g.getBoundingClientRect();
                const d = Math.min(Math.abs(r.top - (b.y + b.height)), Math.abs((r.bottom) - b.y));
                if (d < bd) { bd = d; best = cs; }
            }
            return best.slice(0, 150).map((c) => [c[0], c[1]]); }""", [OPTION_SEL, box])
        loc = page.locator(OPTION_SEL)
        return [(loc.nth(i), t) for i, t in rows]
    except Exception:  # noqa: BLE001
        return []


LAST_READ_COMPLETE = False   # did the last read_combo_options see the WHOLE list? (no scrolling left, aria-setsize matched)


def _list_complete(page, n: int) -> bool:
    """The open list shows every row: its scroll box has nothing hidden and no aria-setsize says there are more. A long / virtualized list that
    renders only some rows is PARTIAL: its first rows are not 'the options' (Nov 24 audit: 8 of 200+ countries were taken as the whole list)."""
    try:
        return bool(page.evaluate("""(n) => { const l = [...document.querySelectorAll('[role=listbox],ul[class*=option i],[class*=menu-list i],[data-automation-id=activeListContainer]')]
            .filter(e => { const r = e.getBoundingClientRect(); return r.width > 3 && r.height > 3; }).pop(); if (!l) return false;
            if (l.scrollHeight > l.clientHeight + 2) return false;
            const o = l.querySelector('[aria-setsize]'); if (o && +o.getAttribute('aria-setsize') > n) return false;
            return true; }""", n))
    except Exception:  # noqa: BLE001
        return False


def read_combo_options(page, loc) -> list[str]:
    """Open a custom dropdown, read its options, close it (so the answer can be matched to a real option). LAST_READ_COMPLETE says whether
    the list was read completely."""
    global LAST_READ_COMPLETE
    LAST_READ_COMPLETE = False
    try:
        close_open_lists(page)
        click(page, loc)
        for _ in range(25):
            page.wait_for_timeout(100)
            opts = visible_options(page, loc)
            if opts:
                texts = list(dict.fromkeys(t for _, t in opts))[:120]
                LAST_READ_COMPLETE = len(texts) < 120 and _list_complete(page, len(texts))
                esc(page)
                page.wait_for_timeout(120)
                if visible_options(page, loc):   # Escape did not close it (toggle-style dropdown): click the control again
                    click(page, loc)
                    page.wait_for_timeout(150)
                return [t for t in texts if not re.match(r"^(select|choose|please|no (results|items|data|options)|nothing found|loading)", t, re.I)]
        esc(page)
    except Exception:  # noqa: BLE001
        pass
    return []


LAST_COMBO = ""   # what the last failed dropdown looked like (for the log: option count + a few texts, never typed values)


def pick_in_scrolling_list(page, loc, names: list[str]) -> bool:
    """Open a listbox button, scroll through ALL its rows (long lists only render the visible ones) and click the row whose text EQUALS one of the
    wanted names (never a prefix guess: type-ahead picked Indonesia for India). True only when the control then shows that text."""
    try:
        box = loc.bounding_box(timeout=1500)
    except Exception:  # noqa: BLE001
        box = None
    if not box:
        return False
    close_open_lists(page)
    click(page, loc)
    page.wait_for_timeout(350)
    for name in names:
        if over_budget():
            break
        # brackets that carry a NAME are part of the answer: "Citizen (India)" is not "Citizen (Finland)" (Nov 18, Micron: comparing with the
        # brackets stripped matched the first "Citizen" row = Finland)
        keep = bool(re.search(r"\([^)]*[A-Za-z]{3,}[^)]*\)", name))
        target = re.sub(r"[^a-z0-9]+", " ", (name if keep else re.sub(r"\(.*\)", "", name)).lower()).strip()
        if len(target) < 3:
            continue
        found = page.evaluate(r"""async ([b, target, keep]) => {
            const norm = (t) => (t || '').toLowerCase().replace(keep ? /[()]/g : /\([^)]*\)/g, ' ').replace(/[^a-z0-9]+/g, ' ').trim();
            const lists = Array.from(document.querySelectorAll('ul[role=listbox]')).filter(u => { const q = u.getBoundingClientRect();
                return q.height > 20 && q.bottom > 0 && q.top < innerHeight && q.top > b.y - 480 && q.top < b.y + b.height + 480; });
            const ul = lists.sort((x, y) => Math.abs(x.getBoundingClientRect().top - b.y) - Math.abs(y.getBoundingClientRect().top - b.y))[0];
            if (!ul) return 'nolist';
            ul.scrollTop = 0; await new Promise(r => setTimeout(r, 60));
            for (let i = 0; i < 120; i++) {
                const hit = Array.from(ul.querySelectorAll('li[role=option]')).find(li => norm(li.innerText) === target);
                if (hit) { hit.scrollIntoView({block: 'center'}); await new Promise(r => setTimeout(r, 120)); return 'ok'; }
                const before = ul.scrollTop; ul.scrollTop += 140; await new Promise(r => setTimeout(r, 40));
                if (ul.scrollTop === before) break;
            }
            return 'absent'; }""", [box, target, keep])
        global LAST_COMBO
        LAST_COMBO = f"scroll-pick '{name[:20]}': {found}"
        if found == "ok":
            # the row is found AGAIN by its text right now (virtualized lists recycle their rows while they scroll: a node stamped earlier is gone)
            try:
                row = page.locator("ul[role=listbox] li[role=option]").filter(has_text=re.compile(r"^\s*" + re.escape(name.strip()) + r"\s*$", re.I)).first
                if not row.count():
                    row = page.locator("ul[role=listbox] li[role=option]").filter(has_text=name.strip()).first
                inner = row.locator("button, [role=button]").first
                (inner if inner.count() else row).click(timeout=2500)
            except Exception:  # noqa: BLE001
                try:
                    page.locator("ul[role=listbox] li[role=option]").filter(has_text=name.strip()).first.evaluate("e => e.click()")
                except Exception:  # noqa: BLE001
                    pass
            page.wait_for_timeout(250)
            shown = ""
            try:
                # the control's OWN text: its wrapper also contains the open list ("India, 2 matches found, British Indian Ocean Territory, India"),
                # which made an unselected box look chosen (Nov 18, Micron "Country of Residence")
                shown = (loc.evaluate("e => { const c = e.cloneNode(true); c.querySelectorAll('[role=listbox],ul,[aria-live],[role=status]').forEach(x => x.remove()); return c.innerText || '' }") or "").strip()
            except Exception:  # noqa: BLE001
                pass
            norm_shown = re.sub(r"[^a-z0-9]+", " ", shown.lower()).strip()
            if shown and (target in norm_shown or norm_shown in target) and not re.match(r"^(select|choose|please)", shown, re.I):
                return True
        elif found == "nolist":
            break
    try:
        esc(page)
    except Exception:  # noqa: BLE001
        pass
    return False


def _popup_closed(page, loc=None) -> bool:
    page.wait_for_timeout(200)
    return not visible_options(page, loc)


def unique_overlap(texts: list[str], value: str) -> str:
    """The ONE option that means value, through the single strict matcher (choose.match_option); "" when none or several (Nov 24 audit:
    a one-shared-word rule took 'Indian (India)' for any 'Asian (Indian)' and similar near misses)."""
    return choose.match_option(value, texts)


def _own_text(loc) -> str:
    """What the control itself shows, WITHOUT the open list / screen-reader text inside its wrapper ("India, 2 matches found, ... India")."""
    try:
        return (loc.evaluate("e => { const c = e.cloneNode(true); c.querySelectorAll('[role=listbox],ul,[aria-live],[role=status]').forEach(x => x.remove()); return (c.innerText || '') + ' ' + [...e.querySelectorAll('input')].map(i => (i.getAttribute('role') === 'combobox' && i.getAttribute('aria-expanded') === 'true' ? '' : i.value)).join(' ') }") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


GENERIC_WORDS = {"citizen", "non", "status", "please", "select", "other", "others", "none", "yes", "prefer", "decline", "identify", "wish", "answer"}


PLACE_ALIASES = [   # (new / local name, name a list is likely to use): Indian places were renamed, lists keep the old names
    ("chhatrapati sambhajinagar", "aurangabad"), ("chh. sambhajinagar", "aurangabad"), ("sambhajinagar", "aurangabad"), ("dharashiv", "osmanabad"),
    ("ahilyanagar", "ahmednagar"), ("bengaluru", "bangalore"), ("bangalore", "bengaluru"), ("mumbai", "bombay"), ("pune", "poona"),
    ("gurugram", "gurgaon"), ("kolkata", "calcutta"), ("chennai", "madras"), ("kochi", "cochin"), ("mysuru", "mysore"), ("prayagraj", "allahabad"),
    ("vadodara", "baroda"), ("thiruvananthapuram", "trivandrum"), ("puducherry", "pondicherry"), ("hubballi", "hubli"), ("belagavi", "belgaum"),
    ("kalaburagi", "gulbarga"), ("shivamogga", "shimoga"), ("tumakuru", "tumkur"), ("vijayapura", "bijapur"), ("varanasi", "benares"),
    ("odisha", "orissa"), ("uttarakhand", "uttaranchal"), ("b.e.", "bachelor of engineering"), ("b.tech", "bachelor of technology"),
]


def value_variants(value: str) -> list[str]:
    """The wanted value first, then equivalents a list may use instead: renamed places (Chhatrapati Sambhajinagar -> Aurangabad), the text without
    its trailing ', city' / bracket, and a shorter form. Used wherever an exact row is missing: never retry the same text, try the next variant."""
    v = re.sub(r"\s+", " ", str(value or "")).strip()
    out: list[str] = [v] if v else []

    def add(x: str) -> None:
        x = re.sub(r"\s+", " ", x).strip(" ,;-")
        if x and x.lower() not in {o.lower() for o in out}:
            out.append(x)

    def aliased(x: str) -> str:
        low = x
        for a, b in PLACE_ALIASES:
            if a in low.lower():   # the FIRST matching alias only (the table holds both directions: applying two would undo the first)
                return re.sub(re.escape(a), b.title() if b.islower() else b, low, flags=re.I)
        return low

    add(aliased(v))
    nobr = re.sub(r"\([^)]*\)", " ", v)
    add(nobr)
    if "," in v:
        add(v.split(",")[0])                      # "Government Engineering College, Chhatrapati Sambhajinagar" -> the college
        add(aliased(v.split(",")[0] + " " + v.split(",")[-1]))
        add(re.sub(r",[^,]*$", "", v))
    # No "first 2-3 words" forms (Nov 24 audit: "Bachelor of" picked "Bachelor of Arts" for Bachelor of Engineering). Shorter SEARCH text for
    # a typeahead is choose.queries_for's job; a row is only accepted when it holds every distinctive word of a real form of the value.
    return out[:8]


_OTHER_ROWS = ["Other", "Others", "Not Listed", "Not listed", "Not Applicable", "None of the above"]


def best_option(texts: list[str], v: str) -> str:
    """The option that MEANS v (choose.match_option: exact / yes-no / range / alias / every distinctive word in exactly ONE row).
    Prefix and substring matches are gone: 'India' picked 'Indiana', 'IT' picked 'Digital Marketing' (Nov 24 audit)."""
    return choose.match_option(v, texts)


def _wd_multi(loc) -> bool:
    try:
        return bool(loc.evaluate("e => !!e.closest('[data-automation-id=multiSelectContainer]')"))
    except Exception:  # noqa: BLE001
        return False


def _wd_selected(loc) -> bool:
    try:
        return bool(loc.evaluate("""e => { const c = e.closest('[data-automation-id=multiSelectContainer]'); if (!c) return false;
            const x = c.querySelector('[data-automation-id=selectedItem], [data-automation-id=selectedItemList] li, [data-automation-id=promptSelectionLabel]');
            return !!(x && (x.innerText || '').trim()); }"""))
    except Exception:  # noqa: BLE001
        return False


_WD_SOURCE_FALLBACKS = ["LinkedIn", "Job Board", "Job Site", "Career Site", "Company Website", "Corporate Website", "Website", "Internet", "Other"]


def _wd_question(loc) -> str:
    """The question text of the Workday form block this control sits in ("How Did You Hear About Us?", "Skills"...)."""
    try:
        return loc.evaluate("""e => { const b = e.closest('[data-automation-id^=formField]'); const l = b && b.querySelector('label,legend,[data-automation-id*=label i]'); return (l && l.innerText || '').trim(); }""") or ""
    except Exception:  # noqa: BLE001
        return ""


_SOURCE_Q = re.compile(r"hear about|how did you|source|referr|found (us|this)", re.I)


def set_workday_multiselect(page, loc, value: str, alts: list[str] | None = None) -> bool:
    """Workday's search-style multiselect. Two kinds of question:
    * "How did you hear about us?": ONE answer; tries the wanted wording, then generic source words (Career Site, Job Board...).
    * a LIST ("Skills": Python, SQL, ...): every item is added on its own, only when the list really offers it. The generic source words are
      NEVER used here (Nov 20: a failed skills list fell back to "Company Website" and a junk skill 'Company Websites' would have been submitted)."""
    q = _wd_question(loc)
    is_source = bool(_SOURCE_Q.search(q))
    alts = list(alts or []) + [x for x in value_variants(value)[1:] if x not in (alts or [])]
    other_ok = bool(re.search(r"school|university|college|institution|field of study|degree|major", q, re.I))
    # one answer that holds a comma ("Government Engineering College, Chhatrapati Sambhajinagar", "Pune, Maharashtra") is ONE item: splitting it
    # searched the city alone, found no row and ended on "Other", which replaced the right college (Dec 5 college_exact). Commas separate items
    # only in a list question that is not about a fact, and never when the whole value is one of the candidate's facts.
    one_fact = other_ok or choose.norm(value) in {choose.norm(f) for f in choose.FACTS} or choose.expand_to_fact(value) != value
    items = [x.strip() for x in re.split(r";" if one_fact else r"[;,]", value) if x.strip()]
    if not is_source and re.search(r"skill", q, re.I):   # a skills list: any row that IS the skill (choose.skill_row), never the strict one-row rule
        # no second try through _wd_add_one: its fact widening turned the skill "Machine Learning" into a profile job title holding those words
        # and searched its words; one of those searches left "IBM Machine Learning for z/OS" in Genpact's box (Dec 5)
        added = 0
        for sk in items[:15]:
            before = selected_items(loc)
            ok = wd_add_skill(page, loc, sk)
            _drop_strays(page, loc, before, lambda h, sk=sk: bool(choose.skill_row([h], sk)))
            added += bool(ok)
        return added > 0
    if not is_source and len(items) > 1:
        added = 0
        for sk in items[:15]:
            before = selected_items(loc)
            ok = _wd_add_one(page, loc, sk, [], fallbacks=False, allow_existing=False)
            _drop_strays(page, loc, before, lambda h, sk=sk: any(choose.same_choice(h, f) or choose.pick([h], [f]).text for f in choose.forms_for(sk)))
            added += bool(ok)
        return added > 0
    return _wd_add_one(page, loc, value, alts, fallbacks=is_source or not q, allow_existing=True, extra=_OTHER_ROWS[:3] if other_ok else None)


import time as _time

FIELD_BUDGET_S = 45   # one field gets this long (all its searches, fallbacks, retries); then the caller moves on (Other / skip / ask), never minutes
_DEADLINE = 0.0


def start_budget(seconds: float = FIELD_BUDGET_S) -> None:
    global _DEADLINE
    _DEADLINE = _time.time() + seconds


def over_budget() -> bool:
    return bool(_DEADLINE) and _time.time() > _DEADLINE


PICKED_FALLBACK = False   # the last choice was a DELIBERATE stand-in row (source question: 'Job portal' not offered -> 'LinkedIn'), not a mis-click
CTX_REQUIRED = False   # is the field being set required? (set by apply_answer): only a required field may end on an "Other" row
LEDGER = choose.Ledger()   # what was typed into which field in this run: the same query is never typed twice


def _wd_choose_one(page, loc, value: str, allow_other: bool, allow_existing: bool = False) -> bool:
    """Search list, chosen by MEANING (choose.py): widen a cut-short answer to the profile fact, search the ladder of forms (full, renamed place, shorter,
    distinctive words, Other), pick only the row that holds all words of a form (several equal rows = ambiguous = narrow the search, never "the first"),
    then READ BACK the chip: a wrong row is removed and the next query tried. Each query is typed once per field."""
    global LAST_COMBO, PICKED_FALLBACK
    q_text = _wd_question(loc)
    key = f"{q_text[:40]}|{norm_key(value)}"
    forms = choose.forms_for(value)
    queries = choose.queries_for(value, forms, other=allow_other)
    trail: list[str] = []
    held0 = selected_items(loc)
    if held0 and allow_existing:   # the field already holds something: keep it only when it IS the wanted value, else remove it and choose again
        if any(choose.pick([h], forms).text or choose.same_choice(h, forms[0]) for h in held0):
            return True
        clear_multiselect(page, loc)
        page.wait_for_timeout(300)
    for q in queries:
        # skip a query only when it FAILED before: one that found the row must stay usable (Dec 5 college_exact: the code step had chosen the
        # exact row, the model filled the field again, the exact query was "seen" and the ladder fell through to Other)
        if LEDGER.seen(key, q) and LEDGER.tried.get(key, {}).get(choose.norm(q)) not in ("exact", "all words", "other row"):
            if __import__("os").environ.get("APPLYBOT_DEBUG_PICK"):
                print(f"[wd1] skip {q!r}: {LEDGER.tried.get(key, {}).get(choose.norm(q))}", flush=True)
            continue
        if over_budget():
            trail.append("time budget used")
            break
        is_other = choose.norm(q) == "other"
        try:
            _scroll(loc)
            click(page, loc)
            page.keyboard.press("Control+A")
            loc.press_sequentially(re.sub(r"\(.*\)", "", q).strip() or q, delay=30, timeout=6000)
            page.keyboard.press("Enter")
            opts: list = []
            for _ in range(30):
                page.wait_for_timeout(120)
                raw = visible_options(page, loc)
                opts = [(o, t) for o, t in raw if t.strip() and not choose.NO_ROWS.match(t)]
                if opts or raw:   # rows, or the list's own "No matches found": the search is answered, do not wait for more
                    break
            texts = [t for _, t in opts]
            p = choose.pick(texts, forms, allow_other=is_other)
            trail.append(f"{q[:22]!r}: {len(texts)} rows" + (f" -> {p.why}" if p.text else (f" (tied: {len(p.ambiguous)})" if p.ambiguous else " (no match)")))
            if __import__("os").environ.get("APPLYBOT_DEBUG_PICK"):
                print(f"[wd1] {trail[-1]} first={texts[:3]}", flush=True)
            LEDGER.note(key, q, (p.why if p.text else ("tied" if p.ambiguous else f"{len(texts)} rows, none fits")))
            if not p.text:
                esc(page)
                continue
            o = next(o for o, t in opts if t == p.text)
            try:
                inner = o.locator("button, [role=button]").first
                if inner.count():
                    o = inner
            except Exception:  # noqa: BLE001
                pass
            if not click(page, o):
                if __import__("os").environ.get("APPLYBOT_DEBUG_PICK"):
                    print(f"[wd1] click on {p.text!r} failed", flush=True)
                esc(page)
                continue
            page.wait_for_timeout(450)
            held = selected_items(loc)
            if __import__("os").environ.get("APPLYBOT_DEBUG_PICK"):
                print(f"[wd1] clicked {p.text!r}, field holds {held}", flush=True)
            if any(choose.same_choice(h, p.text) for h in held):
                LAST_COMBO = "chose " + p.text[:40] + " (" + p.why + ")"
                PICKED_FALLBACK = p.why == "other row"
                esc(page)
                return True
            if held:   # a different row went in (a click landed beside the wanted one): take it out, never keep a wrong value
                clear_multiselect(page, loc)
                LEDGER.note(key, q + " (click)", "wrong row after click: " + held[0][:30])
                page.wait_for_timeout(300)
            esc(page)
        except Exception:  # noqa: BLE001
            continue
    LAST_COMBO = "no row chosen: " + " | ".join(trail)[:300]
    return False


def norm_key(v: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(v).lower()).strip()[:40]


def _wd_add_one(page, loc, value: str, alts: list[str] | None, fallbacks: bool, allow_existing: bool, extra: list[str] | None = None) -> bool:
    """Type one word into the multiselect, press ENTER (the list is only searched then), click the matching row (categories open a second
    list: up to 3 levels), and call it done only when a pill shows. Without `fallbacks` only the wanted wording (and its alternatives) is tried."""
    global LAST_COMBO, PICKED_FALLBACK
    if not fallbacks:   # a fact (school, degree, skill, field of study): choose by meaning with read-back (choose.py)
        return _wd_choose_one(page, loc, value, allow_other=bool(extra) or CTX_REQUIRED, allow_existing=allow_existing)
    seen: set[str] = set()
    words = [w for w in ([value] + list(alts or []) + (_WD_SOURCE_FALLBACKS if fallbacks else []) + list(extra or [])) if w and not (w.lower() in seen or seen.add(w.lower()))]
    for v in words[:10]:
        try:
            _scroll(loc)
            if allow_existing and _wd_selected(loc):
                return True
            click(page, loc)
            page.keyboard.press("Control+A")
            loc.press_sequentially(re.sub(r"\(.*\)", "", v).strip() or v, delay=35, timeout=6000)
            page.keyboard.press("Enter")
            for level in range(3):
                opts = []
                for _ in range(30):
                    page.wait_for_timeout(150)
                    opts = visible_options(page, loc)
                    if opts:
                        break
                texts = [t for _, t in opts]
                LAST_COMBO = f"workday multiselect '{v[:18]}' level {level}: {len(opts)} options e.g. " + " | ".join(t[:24] for t in texts[:5])
                if not opts:
                    break
                pick = choose.match_option(value, texts) or choose.match_option(v, texts)   # never "the first row" of a category list
                if not pick:
                    break
                o = next(o for o, t in opts if t == pick)
                if not click(page, o):
                    break
                page.wait_for_timeout(500)
                if _wd_selected(loc):
                    esc(page)
                    PICKED_FALLBACK = norm_key(v) != norm_key(value) and v in (_WD_SOURCE_FALLBACKS + list(extra or []))
                    return True
            esc(page)
        except Exception:  # noqa: BLE001
            continue
    return allow_existing and _wd_selected(loc)


def set_combo(page, loc, value: str, alts: list[str] | None = None) -> bool:
    """Custom dropdown / search-box dropdown (Workday...): open it, type a NAME to filter (never '+91': the list is searched by name),
    click the option that means the same as value, and only call it done when the list has closed. Keyboard (Down + Enter) as a fallback."""
    global LAST_COMBO
    if _wd_multi(loc):
        return set_workday_multiselect(page, loc, value, alts)
    alts = list(alts or []) + [x for x in value_variants(value)[1:] if x not in (alts or [])]   # renamed places / shorter forms when the exact row is missing
    tries = [value] + [a for a in alts if a != value]
    is_input = False
    try:
        is_input = loc.evaluate("e => e.tagName === 'INPUT' || e.isContentEditable")
    except Exception:  # noqa: BLE001
        pass
    full_value = value
    if is_input:   # names first ("india"), codes / numbers last
        tries.sort(key=lambda t: not re.search(r"[A-Za-z]{3,}", t))
        # a type-ahead list opened with a generic word lists ARBITRARY entries (Micron citizenship: 'Citizen' -> Finland first): search by the
        # distinctive bracketed part ('Citizen (India)' -> 'India') before the generic one
        inner = [m.group(1).strip() for t in list(tries) for m in [re.search(r"\(([^)]*[A-Za-z]{3,}[^)]*)\)", t)] if m]
        tries = inner + [t for t in tries if t not in inner]
    if not is_input:
        # the full wording first; the bracket-stripped form only when the brackets hold no name ("India (+91)" -> "India")
        names = [t for t in tries if re.search(r"[A-Za-z]{3,}", t)]
        names += [re.sub(r"\(.*\)", "", t).strip() for t in tries
                  if re.search(r"[A-Za-z]{3,}", t) and not re.search(r"\([^)]*[A-Za-z]{3,}[^)]*\)", t)]
        if names and pick_in_scrolling_list(page, loc, names[:6]):
            return True
    close_open_lists(page)   # a list left open by the PREVIOUS dropdown (Workday keeps it open after a choice) would swallow this click: close it first
    for attempt, v in enumerate(tries[:5]):
        if over_budget():
            break
        try:
            if not visible_options(page, loc):
                click(page, loc)
            if is_input:
                page.keyboard.press("Control+A")
                loc.press_sequentially(re.sub(r"\(.*\)", "", v).strip() or v, delay=15, timeout=6000)
            opts = []
            for _ in range(20):
                page.wait_for_timeout(100)
                opts = visible_options(page, loc)
                if opts:
                    break
            if is_input and (not opts or all(re.match(r"^\W*(no (options?|results?|matches)( found)?)\W*$", t, re.I) for _, t in opts)):
                # typing the whole answer filtered the list to nothing ("No, I am not a protected veteran" is not inside the
                # option "I am not a protected veteran"): clear the filter and choose from the FULL list instead
                page.keyboard.press("Control+A")
                page.keyboard.press("Backspace")
                for _ in range(15):
                    page.wait_for_timeout(100)
                    opts = visible_options(page, loc)
                    if opts:
                        break
            texts = [t for _, t in opts]
            pick = best_option(texts, full_value) or best_option(texts, v)
            if not pick and (attempt > 0 or is_input):   # loose synonyms ("website" ~ "Corporate Website") only AFTER the exact wording had its chance (type-ahead below)
                pick = alias_match(v, texts)
            if pick:
                o = next(o for o, t in opts if t == pick)
                try:   # a list row is often <li><button>: the click must land on the button (Micron: the <li> click selected nothing)
                    inner = o.locator("button, [role=button]").first
                    if inner.count():
                        o = inner
                except Exception:  # noqa: BLE001
                    pass
                if click(page, o):
                    page.wait_for_timeout(200)
                    if not is_input:   # a plain dropdown shows what it holds: an unchanged "Select" means the click selected nothing
                        own = ""
                        try:
                            own = (loc.evaluate("e => { const c = e.cloneNode(true); c.querySelectorAll('[role=listbox],ul,[aria-live],[role=status]').forEach(x => x.remove()); return c.innerText || '' }") or "").strip()
                        except Exception:  # noqa: BLE001
                            own = pick
                        if re.match(r"^(select|choose|please|--)", own, re.I) or not own:
                            esc(page)
                            continue
                    esc(page)   # close the list so it does not cover the next field
                    page.wait_for_timeout(120)
                    # READ BACK: the control must now show the chosen row (a click is not proof: a typed filter text or a click beside the row
                    # looked "set" before, Nov 24 audit). A search box that keeps no visible value is accepted only when its list has closed.
                    own = _own_text(loc)
                    if (own and choose.same_choice(own, pick)) or (not own and is_input and _popup_closed(page, loc)):
                        return True
                    LAST_COMBO = f"clicked {pick[:30]!r} but the control shows {own[:30]!r}"
                    continue
                try:
                    o.hover()
                except Exception:  # noqa: BLE001
                    pass
                page.keyboard.press("Enter")
                if _popup_closed(page, loc):
                    return True
            if not pick and not is_input:
                # a long scrolling list shows only some rows: type the name (a listbox jumps to the item that starts with it) and press Enter
                # Type-ahead list that shows only a few arbitrary rows (Micron): SEARCH for the distinctive text, then click the row whose FULL text
                # is the answer, and check the box really holds it. Never press Enter on "whatever came first" ("Citizen" -> Citizen (Finland)).
                m_in = re.search(r"\(([^)]*[A-Za-z]{3,}[^)]*)\)", full_value)
                search = m_in.group(1).strip() if m_in else re.sub(r"\(.*\)", "", v).strip()
                if re.search(r"[A-Za-z]{3,}", search):
                    page.keyboard.type(search, delay=70)
                    opts2 = []
                    for _ in range(15):
                        page.wait_for_timeout(120)
                        opts2 = visible_options(page, loc)
                        if opts2:
                            break
                    texts2 = [t for _, t in opts2]
                    pick2 = best_option(texts2, full_value) or unique_overlap(texts2, full_value)
                    if pick2:
                        o2 = next(o for o, t in opts2 if t == pick2)
                        try:
                            inner2 = o2.locator("button, [role=button]").first
                            if inner2.count():
                                o2 = inner2
                        except Exception:  # noqa: BLE001
                            pass
                        if click(page, o2):
                            page.wait_for_timeout(250)
                            if _own_text(loc) and not re.match(r"^(select|choose|please|--)", _own_text(loc), re.I):
                                esc(page)
                                return True
                    page.keyboard.press("Control+A")
                    page.keyboard.press("Backspace")
            LAST_COMBO = f"{len(opts)} options visible, e.g. " + " | ".join(t[:26] for t in texts[:5]) + f" (input={is_input}, tried {v[:14]})"
            esc(page)
        except Exception:  # noqa: BLE001
            continue
    return False


_NO_ROWS = re.compile(r"^\W*(no (options?|results?|matches|items?|data|records)( found)?\.?|nothing found|loading|searching|select( one)?|choose|please select)\W*$", re.I)
_OTHER_ROW = re.compile(r"^\W*(other|others|not listed|not applicable|n/?a|none( of the above)?|prefer not|not specified)\b", re.I)


_ROWS_JS = r"""() => [...document.querySelectorAll('[role=option],[data-automation-id=promptOption],[role=listbox] li,li[role=menuitem],[role=menuitem]')]
    .filter((e) => { const r = e.getBoundingClientRect(); return r.width > 3 && r.height > 3; }).map((e) => (e.innerText || '').replace(/\s+/g, ' ').trim())"""
_CLICK_ROW_JS = r"""(t) => { const o = [...document.querySelectorAll('[role=option],[data-automation-id=promptOption],[role=listbox] li,li[role=menuitem],[role=menuitem]')]
    .find((e) => (e.innerText || '').replace(/\s+/g, ' ').trim() === t); if (!o) return false;
    for (const n of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) o.dispatchEvent(new MouseEvent(n, {bubbles: true, cancelable: true, view: window}));
    return true; }"""


def js_pick(page, loc, wanted: str = "") -> str:
    """Choose a row of a dropdown THROUGH THE PAGE'S OWN CODE (a DOM click, no real mouse: an overlay or a wrong focus cannot swallow it).
    The row must MEAN the wanted value (choose.match_option); an "Other" row only for a required field. Nothing fits = '' (the caller asks the
    owner or leaves an optional field empty). There is no 'best row anyway' any more: Yes->Hyderabad, Karnataka->Kerala (Nov 24 audit)."""
    try:
        close_open_lists(page)
        loc.evaluate("e => { e.scrollIntoView({block: 'center'}); e.focus(); e.click(); }")
        rows: list[str] = []
        for _ in range(12):
            page.wait_for_timeout(150)
            rows = [t for t in dict.fromkeys(page.evaluate(_ROWS_JS)) if t and not _NO_ROWS.match(t)]
            if rows:
                break
        pick = choose.match_option(wanted, rows, allow_other=CTX_REQUIRED) if rows else ""
        if not pick or not page.evaluate(_CLICK_ROW_JS, pick):
            close_open_lists(page)
            return ""
        page.wait_for_timeout(500)
        try:
            close_open_lists(page)
        except Exception:  # noqa: BLE001
            pass
        return pick
    except Exception:  # noqa: BLE001
        return ""


def selected_items(loc) -> list[str]:
    """What a Workday search list currently HOLDS (its `value` stays empty: the choice sits in "N items selected" / the selected-item list)."""
    try:
        return [x for x in (loc.evaluate("""e => { const c = e.closest('[data-automation-id=multiSelectContainer]'); if (!c) return [];
            return [...c.querySelectorAll('[data-automation-id=selectedItem]')].map((x) => (x.innerText || '').replace(/\\s+/g, ' ').trim()); }""") or []) if x]
    except Exception:  # noqa: BLE001
        return []


def clear_multiselect(page, loc) -> int:
    """Remove every item already selected in a Workday search list (a wrong choice saved in the draft stays on the field and the search then shows only
    that one row). Clicks each item's delete button through the page's own code. Returns how many were removed."""
    try:
        return int(loc.evaluate("""e => { const c = e.closest('[data-automation-id=multiSelectContainer]'); if (!c) return 0; let n = 0;
            c.querySelectorAll('[data-automation-id=DELETE_charm],[data-automation-id*=DELETE],[data-automation-id*=delete]').forEach((b) => { b.click(); n++; });
            return n; }""") or 0)
    except Exception:  # noqa: BLE001
        return 0


def remove_items(loc, texts: list[str]) -> int:
    """Remove only the named items from a Workday search list (each chip's own delete button), keep the rest."""
    try:
        return int(loc.evaluate("""(e, want) => { const c = e.closest('[data-automation-id=multiSelectContainer]'); if (!c) return 0; let n = 0;
            const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
            const sel = '[data-automation-id=DELETE_charm],[data-automation-id*=DELETE],[data-automation-id*=delete]';
            [...c.querySelectorAll('[data-automation-id=selectedItem]')].forEach((x) => {
                if (!want.includes(norm(x.innerText))) return;
                const b = x.querySelector(sel) || (x.closest('li') && x.closest('li').querySelector(sel)) || (x.parentElement && x.parentElement.querySelector(sel));
                if (b) { b.click(); n++; } });
            return n; }""", [str(t) for t in texts]) or 0)
    except Exception:  # noqa: BLE001
        return 0


def _drop_strays(page, loc, before: list[str], wanted) -> list[str]:
    """After one item's attempt: every chip that was NOT there before and is not the wanted item came from a stray Enter / click: take it out
    (a wrong skill must never stay in the draft). Returns the chips removed."""
    try:
        page.wait_for_timeout(200)
        strays = [h for h in selected_items(loc) if h not in before and not wanted(h)]
        if strays:
            remove_items(loc, strays)
            page.wait_for_timeout(300)
            print(f"      removed a stray choice from the list: {strays}", flush=True)
        return strays
    except Exception:  # noqa: BLE001
        return []


LAST_FALLBACK = ""   # what the last fallback saw (control kind, how many rows, which searches), for the log


def _is_search_list(loc) -> bool:
    """A search-type list shows nothing until something is typed (Workday: input placeholder "Search", enterkeyhint=search)."""
    try:
        return bool(loc.evaluate("e => e.tagName === 'INPUT' && (/search/i.test(e.getAttribute('placeholder') || '') || /search/i.test(e.getAttribute('enterkeyhint') || '') || !!e.closest('[data-automation-id=multiSelectContainer]'))"))
    except Exception:  # noqa: BLE001
        return False


_NEG = re.compile(r"\b(not|no|never|none|don'?t|do not|decline|disagree|refuse|cannot|can'?t|unwilling|neither)\b", re.I)


def has_negation(text: str) -> bool:
    """Does the option say no / not / decline? Judged by its first words: "I do not agree to be bound..." is negative, "I agree to be bound ... and understand
    that I must not disclose..." is not (a later "not" belongs to the promise, not to the answer)."""
    return bool(_NEG.search(" ".join(str(text or "").split()[:5])))


def _row_score(wanted_words: list[str], wnorm: str, row: str, wanted: str = "") -> float:
    """How well a list row fits the wanted text: shared words + similarity, and the OPPOSITE MEANING never fits ("I agree" must not pick "I do not
    agree to be bound", which shares the word "agree": Nov 20, a confidentiality agreement was answered "do not agree")."""
    import difflib

    rw = set(re.findall(r"[a-z0-9]{3,}", row.lower()))
    overlap = (sum(1 for w in wanted_words if w in rw) / len(wanted_words)) if wanted_words else 0.0
    score = 0.7 * overlap + 0.3 * difflib.SequenceMatcher(None, wnorm, _norm(row)).ratio()
    if wanted and has_negation(wanted) != has_negation(row):
        score -= 0.8
    return score


def choose_fallback(page, loc, wanted: str = "", hint: str = "") -> str:
    """The value could not be set the normal way. LOOK at the control first (owner, Nov 20: "understand what the field is, what options it has, what you
    can choose"), then decide:
      1. a FIXED list shows its rows when opened; a SEARCH list shows nothing until something is typed, so it is searched with the wanted text and then
         with each distinctive word of it, and with "Other" (the rows of every search are collected);
      2. every row seen is scored against the wanted text (shared words + similarity); the best one is taken;
      3. when nothing is close: an "Other / not listed / none" row, else the best row anyway (a required field must not stay empty).
    Works for any list and any wording; it never needs to know the value. Returns the picked text or ''."""
    global LAST_FALLBACK
    wnorm = _norm(wanted)
    words = [w for w in dict.fromkeys(re.findall(r"[a-z0-9]{4,}", wanted.lower()))]
    alt_words = [w for v in value_variants(wanted)[1:] for w in re.findall(r"[a-z0-9]{4,}", v.lower()) if w not in words]   # equivalents (renamed places...)
    search = _is_search_list(loc)
    first = [" ".join(wanted.replace(",", " ").split()[:3])] if wanted.strip() else []
    # "Other" comes right after the first real search: the field's own time budget used to run out before the last query, and without an Other row in the
    # pool the closest-looking row was taken (a different college of the same name pattern: Nov 23 mock, 'Bhavnagar')
    queries = [""] if not search else first + (["Other - " + hint] if hint else []) + ["Other"] + sorted(words, key=len, reverse=True)[:4] + list(dict.fromkeys(alt_words))[:3]
    queries = [q for i, q in enumerate(queries) if q not in queries[:i]] or [""]

    def open_and_read(q: str) -> list[tuple]:
        close_open_lists(page)
        _scroll(loc)
        click(page, loc)
        page.keyboard.press("Control+A")
        if q:
            loc.press_sequentially(q, delay=40, timeout=4000)
            page.keyboard.press("Enter")
        for _ in range(24):
            page.wait_for_timeout(150)
            rows = [(o, t) for o, t in visible_options(page, loc) if t.strip() and not _NO_ROWS.match(t)]
            if rows:
                return rows
        return []

    pool: dict[str, str] = {}   # row text -> the search that showed it
    for q in queries:
        if over_budget() and pool:
            break
        try:
            for _o, t in open_and_read(q):
                pool.setdefault(t, q)
        except Exception:  # noqa: BLE001
            continue
    LAST_FALLBACK = f"{'search' if search else 'fixed'} list: {len(pool)} rows seen via {len(queries)} search(es)"
    if not pool:
        try:
            close_open_lists(page)
        except Exception:  # noqa: BLE001
            pass
        return ""
    pick = choose.match_option(wanted, list(pool))   # the ONE row that means the value (no similarity score: Nov 24 audit)
    if not pick and CTX_REQUIRED:   # nothing means it: a REQUIRED field may take the list's own Other / Not listed row, never a neighbouring row
        # "Other - <country>" rows exist per country (Workday school lists): the candidate's own country first
        pick = next((t for t in pool if _OTHER_ROW.match(t) and hint and hint.lower() in t.lower()), "") or next((t for t in pool if _OTHER_ROW.match(t)), "")
    if not pick:   # no row means it and no Other row: a wrong factual value is worse than none (the caller asks / skips an optional field)
        if True:
            try:
                close_open_lists(page)
            except Exception:  # noqa: BLE001
                pass
            return ""
    q = pool[pick]
    try:
        for o, t in open_and_read(q):
            if t == pick:
                try:
                    inner = o.locator("button, [role=button]").first
                    if inner.count():
                        o = inner
                except Exception:  # noqa: BLE001
                    pass
                if click(page, o):
                    page.wait_for_timeout(400)
                    try:
                        esc(page)
                    except Exception:  # noqa: BLE001
                        pass
                    return pick
    except Exception:  # noqa: BLE001
        pass
    try:
        close_open_lists(page)
    except Exception:  # noqa: BLE001
        pass
    return ""


_UPLOAD_ERR = re.compile(r"(upload|file).{0,40}(fail|error|unsupported|invalid|too large|not allowed|could not)|(unsupported|invalid) (file|format)|(fail|error)\w* (to )?upload", re.I)
_FILE_BTN = re.compile(r"select file|upload|browse|attach|choose file|add file|drop", re.I)


def upload_seen(page, loc, stem: str) -> str:
    """Did the page ACCEPT the file? 'name' = its name is shown, 'kept' = the input still holds it, 'error' = the page says the upload failed, '' = no sign."""
    try:
        st = page.evaluate("""([stem]) => { const t = (document.body.innerText || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ');
            return { name: !!stem && t.includes(stem), busy: !!document.querySelector('[aria-busy=true],[role=progressbar],.spinner,[class*=uploading i]') }; }""", [stem])
        if st.get("name"):
            return "name"
        if st.get("busy"):
            return "busy"
    except Exception:  # noqa: BLE001
        pass
    try:
        if loc.evaluate("e => !!(e.files && e.files.length)"):
            return "kept"
    except Exception:  # noqa: BLE001
        pass
    return ""


def accept_upload_confirm(page) -> bool:
    """A confirmation the page raises BECAUSE of our upload ("Uploading your CV again will overwrite the prefilled data. Do you wish to proceed?" on
    SuccessFactors; "Replace file?"): answer Yes / OK. Only dialogs that talk about the upload are touched."""
    try:
        return bool(page.evaluate("""() => {
            const vis = (e) => { const r = e.getBoundingClientRect(), cs = getComputedStyle(e); return r.width > 20 && r.height > 10 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
            for (const d of document.querySelectorAll('[role=dialog],[role=alertdialog],dialog[open],[class*=modal i],[class*=dialog i],[class*=popup i]')) {
                if (!vis(d)) continue; const t = (d.innerText || '').toLowerCase();
                if (!/(upload|replace|overwrite|resume|cv|attachment)/.test(t) || !/(proceed|overwrite|replace|continue|sure)/.test(t)) continue;
                const b = Array.from(d.querySelectorAll('button,[role=button],input[type=button],input[type=submit],a')).find((x) => vis(x) && /^(yes|ok|okay|proceed|continue|confirm|replace)$/i.test((x.innerText || x.value || '').trim()));
                if (b) { b.click(); return true; }
            }
            return false; }"""))
    except Exception:  # noqa: BLE001
        return False


def upload(page, loc, path: str) -> bool:
    """Attach the resume AND CHECK THAT THE PAGE TOOK IT (owner, Nov 23: NTT DATA did not move on because the resume never registered, while the run
    believed it had uploaded and chased a "phone" error). Tries the input directly; when the page shows no sign (name, or an input that kept the file), uses
    the page's own file-chooser button like a person would. Returns True only with a sign of success."""
    import os

    stem = re.sub(r"[^a-z0-9]+", " ", os.path.splitext(os.path.basename(path))[0].lower()).strip()
    for attempt in (0, 1):
        try:
            if attempt == 0:
                loc.set_input_files(path, timeout=8000)
            else:   # the visible button that opens the chooser (Select File / Upload / Browse), pressed with a real click
                btn = page.get_by_role("button", name=_FILE_BTN).first
                if not btn.count():
                    btn = page.get_by_text(_FILE_BTN).first
                with page.expect_file_chooser(timeout=6000) as fc:
                    btn.click(timeout=4000)
                fc.value.set_files(path)
        except Exception:  # noqa: BLE001
            continue
        for _ in range(16):   # up to ~6 s: uploads show a spinner, then the name
            page.wait_for_timeout(400)
            if accept_upload_confirm(page):
                page.wait_for_timeout(800)
            seen = upload_seen(page, loc, stem)
            if seen in ("name", "kept"):
                page.wait_for_timeout(500)
                try:
                    bad = page.evaluate("() => (document.body.innerText || '').slice(0, 6000)")
                    if _UPLOAD_ERR.search(bad or "") and seen != "name":
                        break
                except Exception:  # noqa: BLE001
                    pass
                return True
            if seen == "busy":
                continue
    return False


def apply_answer(page, snap: dict, field: dict[str, Any], ans: dict[str, Any]) -> bool:
    global CTX_REQUIRED, PICKED_FALLBACK
    PICKED_FALLBACK = False
    start_budget()   # EVERY field starts its own clock (a deadline left over from the previous field made the next one give up at once)
    k, value = field["kind"], ans["value"]
    if not value:
        return False
    CTX_REQUIRED = bool(field.get("required"))
    if k == "radio":
        return choose_radio(page, snap, field, value)
    loc = locate(snap, field["id"])
    if k == "checkbox":
        return set_checkbox(page, loc, value == "true")
    if k == "select":
        return set_select(page, loc, value)
    if k == "combo":
        return set_combo(page, loc, value, ans.get("alts"))
    return set_text(page, loc, value)



def wd_add_skill(page, loc, skill: str) -> bool:
    """Workday skills box: type the skill, Enter, take the row that IS the skill (choose.skill_row), read the chip back."""
    if any(choose.skill_row([h], skill) for h in selected_items(loc)):
        return True   # already there
    try:
        _scroll(loc)
        click(page, loc)
        page.keyboard.press("Control+A")
        loc.press_sequentially(skill, delay=25, timeout=6000)
        page.keyboard.press("Enter")
        texts: list[str] = []
        opts: list = []
        for _ in range(30):
            page.wait_for_timeout(120)
            raw = visible_options(page, loc)
            opts = [(o, t) for o, t in raw if t.strip() and not choose.NO_ROWS.match(t)]
            if opts or raw:
                break
        texts = [t for _, t in opts]
        row = choose.skill_row(texts, skill)
        if not row:
            esc(page)
            return False
        o = next(o for o, t in opts if t == row)
        try:
            inner = o.locator("button, [role=button]").first
            if inner.count():
                o = inner
        except Exception:  # noqa: BLE001
            pass
        click(page, o)
        page.wait_for_timeout(450)
        ok = any(choose.skill_row([h], skill) for h in selected_items(loc))
        esc(page)
        return ok
    except Exception:  # noqa: BLE001
        return False
