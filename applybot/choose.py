"""How to choose ONE row of a list that may hold hundreds of rows, without guessing and without repeating yourself.

Pure logic (no browser): actions.py asks these functions; they never touch a page.

    forms_for(value)      every way the wanted value may be written in a list: itself, its longer profile fact ("Government Engineering College"
                          -> "Government Engineering College, <city>"), renamed places (Chhatrapati Sambhajinagar -> Aurangabad), the part before
                          a comma, ...   (generic: tables are data, the ladder is the same for every field)
    pick(rows, forms)     -> Pick(text, why, ambiguous): the ONE row that means the wanted value, or "" when nothing does / several rows tie.
                          A row means the wanted value when it contains ALL distinctive words of one form ("Government Engineering College,
                          Aurangabad" holds every word of the Aurangabad form). Several equally good rows = ambiguous = NO guess ("first of 16").
    same_choice(shown, picked)  read-back check: does the control now show the row that was clicked?
    queries_for(value, forms)   the search ladder for typeahead lists: full text, no-bracket text, each form, each distinctive word (longest first),
                          never the same query twice (Ledger)
    Ledger                what was tried per field in this run (query -> outcome): the same query is never typed twice.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

FACTS: list[str] = []   # strings the candidate's profile holds (institutions, employers, titles, places): set by the engine at start

_STOP = {"the", "and", "of", "for", "in", "at", "to", "a", "an", "or", "with", "from", "not", "no", "is", "are", "my", "me", "i"}
OTHER_ROW = re.compile(r"^\W*(other|others|not listed|not applicable|n/?a|none( of the above)?|prefer not|not specified|my .* is not (listed|here))\b", re.I)
NO_ROWS = re.compile(r"^\W*(no (options?|results?|matches|items?|data|records)( found)?\.?|nothing found|loading|searching|select( one)?|choose|please select)\W*$", re.I)


def norm(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+#. ]+", " ", unicodedata.normalize('NFKD', (t or "")).encode('ascii', 'ignore').decode().lower().replace("&", " and "))).strip()


def tokens(t: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", unicodedata.normalize('NFKD', (t or "")).encode('ascii', 'ignore').decode().lower()) if w not in _STOP and (len(w) > 1 or w.isdigit())]


def set_facts(profile: dict) -> None:
    """Collect the profile strings a short answer may have been cut from (the AI often writes 'Government Engineering College' for the full name)."""
    out: list[str] = []
    for e in profile.get("education") or []:
        out += [str(e.get(k) or "") for k in ("institution", "degree", "field")]
    for e in profile.get("experience") or []:
        out += [str(e.get(k) or "") for k in ("employer", "title")]
    pe = profile.get("personal") or {}
    out += [str(pe.get(k) or "") for k in ("city", "state", "country", "address")]
    FACTS[:] = [x.strip() for x in out if x and len(x.strip()) > 3]


def expand_to_fact(value: str) -> str:
    """A value that is a strict part of exactly ONE profile fact is that fact ('Government Engineering College' is the start of the institution)."""
    nv = norm(value)
    if len(nv) < 6:
        return value
    hits = {f for f in FACTS if nv in norm(f) and len(norm(f)) > len(nv) + 3 and re.search(rf"(?<![a-z0-9]){re.escape(nv)}(?![a-z0-9])", norm(f))}
    return next(iter(hits)) if len(hits) == 1 else value


def forms_for(value: str, place_aliases=None) -> list[str]:
    """All the ways the wanted value may be written: itself first, then (cut short) variants. No duplicates."""
    v = re.sub(r"\s+", " ", str(value or "")).strip()
    out: list[str] = []

    def add(x: str) -> None:
        x = re.sub(r"\s+", " ", x or "").strip(" ,;-")
        if x and norm(x) not in {norm(o) for o in out}:
            out.append(x)

    full = expand_to_fact(v)
    add(full)
    add(v)
    try:   # renamed places etc. live in actions.value_variants (one table, both directions)
        from .actions import value_variants
        for src in (full, v):
            for x in value_variants(src):
                add(x)
    except Exception:  # noqa: BLE001
        pass
    nobr = re.sub(r"\([^)]*\)", " ", full)
    add(nobr)
    if "," in full:
        head = full.split(",")[0]
        add(head)
        try:   # the renamed form of the short one too: "Bangalore, Karnataka, India" -> "Bengaluru" (Dec 5 DataArt lists only "Bengaluru")
            from .actions import value_variants
            for x in value_variants(head):
                add(x)
        except Exception:  # noqa: BLE001
            pass
    return out[:10]


@dataclass
class Pick:
    text: str = ""
    why: str = ""
    ambiguous: list[str] = field(default_factory=list)   # rows that tied (shown in the log, never guessed between)


def _cover(form_tokens: list[str], row_tokens: set[str]) -> float:
    return (sum(1 for w in form_tokens if w in row_tokens) / len(form_tokens)) if form_tokens else 0.0


def _lead_ok(row: str, form_words: set, full_words: set) -> bool:
    """Words a row puts BEFORE the wanted words name a different thing ("Actuarial Science" is not "Science", Dec 5 Ensemble: the A-rows of a long
    list were visible and the one holding "science" was taken); words AFTER them qualify it ("Python (Programming Language)", "Bengaluru,
    Karnataka, India"). So leading words must themselves belong to the wanted value."""
    rt = tokens(row)
    k = next((i for i, w in enumerate(rt) if w in form_words), 0)
    return set(rt[:k]) <= full_words


def pick(rows: list[str], forms: list[str], allow_other: bool = False) -> Pick:
    """The ONE row that means the wanted value.

    Per form (first = the most specific): a row qualifies when it holds ALL the form's words. Best = exact text, else the row with the fewest extra
    words ("Python" -> "Python" not "Python (Programming Language), Advanced"). If several different rows tie, that is ambiguous: the caller
    narrows the search (next form / more words) instead of taking the first one. Nothing qualifies -> '' (or the Other row when allowed)."""
    rows = [r for r in dict.fromkeys(r.strip() for r in rows) if r and not NO_ROWS.match(r)]
    if not rows:
        return Pick()
    rtok = {r: set(tokens(r)) for r in rows}
    # A CUT form (its words are a strict part of an earlier form: "Government Engineering College" from "..., Chhatrapati Sambhajinagar",
    # "Bachelor of Engineering" from "... (Information Technology)") dropped the words that told rows apart. Through a cut form a row may hold
    # nothing beyond the full forms' words: "Government Engineering College, Ahmedabad" puts ANOTHER place where ours was dropped (Dec 5:
    # a virtualized list showed that one row and it was taken). Full forms keep "extra words are fine" ("Python" -> "Python (Programming Language)").
    ftoks = [set(tokens(f)) for f in forms]
    cut = [any(ft < ftoks[j] for j in range(i)) for i, ft in enumerate(ftoks)]
    full_words = set().union(*[ft for ft, c in zip(ftoks, cut) if not c]) if forms else set()
    tie = Pick()
    for i, form in enumerate(forms):
        nf = norm(form)
        exact = [r for r in rows if norm(r) == nf]
        if exact:
            return Pick(exact[0], "exact")
        ft = tokens(form)
        if not ft:
            continue
        hits = [r for r in rows if _cover(ft, rtok[r]) >= 0.999 and not OTHER_ROW.match(r)
                and (not cut[i] or rtok[r] - set(ft) <= full_words) and _lead_ok(r, set(ft), full_words)]
        if not hits:
            continue
        extra = {r: len(rtok[r] - set(ft)) for r in hits}
        best = min(extra.values())
        top = [r for r in hits if extra[r] == best]
        if len(top) == 1:
            return Pick(top[0], "all words")
        tie = tie if tie.ambiguous else Pick("", "ambiguous", top[:6])   # remember the first (most specific) tie; a looser form may still find ONE row
    if allow_other:
        oth = [r for r in rows if OTHER_ROW.match(r)]
        if oth:
            return Pick(oth[0], "other row")
    return tie


def same_choice(shown: str, picked: str) -> bool:
    """Read-back check: does the control show the row that was clicked? (chip text, button text or input value; extra words around it are fine)"""
    a, b = set(tokens(shown)), set(tokens(picked))
    if not (a and b):
        return False
    if b <= a:   # the control shows MORE words: fine only when they come after ("Python (Programming Language)"), never before
        return _lead_ok(shown, b, b)   # ("Actuarial Science" is not "Science": Dec 5 Ensemble kept a wrong saved value through this check)
    return a <= b or len(a & b) / max(len(b), 1) >= 0.85


def queries_for(value: str, forms: list[str] | None = None, other: bool = True) -> list[str]:
    """What to TYPE into a search list, most specific first. Each query once. Ends with the single most distinctive words, then 'Other'."""
    forms = forms or forms_for(value)
    out: list[str] = []

    def add(q: str) -> None:
        q = re.sub(r"\s+", " ", q or "").strip()
        if len(q) >= 2 and norm(q) not in {norm(o) for o in out}:
            out.append(q)

    for f in forms:
        add(re.sub(r"\([^)]*\)", " ", f))
        if len(tokens(f)) > 3:
            add(" ".join(f.replace(",", " ").split()[:3]))
    if other:   # "in the worst case type Other and move on": right after the real name forms, BEFORE the single-word searches (they return dozens of equal rows)
        add("Other")
    words: list[str] = []
    for f in forms:
        words += [w for w in tokens(f) if len(w) >= 4 and w not in words]
    for w in sorted(words, key=len, reverse=True)[:3]:
        add(w)
    return out[:12]


_NEG = re.compile(r"(?<![a-z])(not|no|never|don.?t|do not|does not|doesn.?t|cannot|can.?t|won.?t|decline|disagree|without)(?![a-z])", re.I)
_YES = re.compile(r"^\W*(yes|y|true|i am|i do|i have|i will|i can)\b", re.I)
_NO = re.compile(r"^\W*(no|n|false)\b", re.I)


def _num_option(x: float, n: str) -> bool:
    r = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)", n)
    if r:
        return float(r.group(1)) <= x <= float(r.group(2))
    lt = re.search(r"(less than|under|below|<)\s*(\d+(?:\.\d+)?)", n)
    if lt:
        return x < float(lt.group(2))
    mp = re.search(r"(\d+(?:\.\d+)?)\s*\+|(\d+(?:\.\d+)?)\s*(?:or more|and above|or above)", n)
    if mp:
        return x >= float(mp.group(1) or mp.group(2))
    return x == 0 and bool(re.search(r"\bfresher\b|\bno experience\b|^0$|\bnone\b|\bimmediate(ly)?\b|\bno notice\b", n))


def match_option(value: str, options: list[str], allow_other: bool = False) -> str:
    """THE option matcher of the whole system (extension answers, company-site runner, answer bank). Strict on purpose:

    exact text -> yes/no (only rows that START with yes / no, one of each) -> number in a range row -> alias group (equal meaning) -> ALL words of
    the value (or one of its forms) inside exactly ONE row. Several rows equally good = ambiguous = "". Nothing qualifies = "" (the caller then
    searches the list, asks the owner, or leaves an optional field empty). There is no 'closest row', no fuzzy ratio, no 'first row'.
    A row with a negation never stands for a value without one ("I agree" never picks "I do not agree")."""
    if not value or not options:
        return ""
    rows = [o for o in dict.fromkeys(str(o).strip() for o in options) if o and not NO_ROWS.match(o)]
    if not rows:
        return ""
    nv = norm(value)
    exact = [o for o in rows if norm(o) == nv]
    if len(exact) >= 1:
        return exact[0]
    neg = bool(_NEG.search(nv))
    same = [o for o in rows if bool(_NEG.search(norm(o))) == neg] or []
    if nv in {"yes", "true", "y"}:
        hit = [o for o in rows if _YES.match(norm(o)) and not _NEG.search(norm(o))]
        return hit[0] if len(hit) == 1 else ""
    if nv in {"no", "false", "n"}:
        hit = [o for o in rows if _NO.match(norm(o))]
        return hit[0] if len(hit) == 1 else ""
    if re.fullmatch(r"\d+(?:\.\d+)?", nv):
        hit = [o for o in rows if _num_option(float(nv), o.lower())]
        return hit[0] if len(hit) == 1 else ""
    try:
        from .answerbank import alias_match
        a = alias_match(value, same or rows)
        if a:
            return a
    except Exception:  # noqa: BLE001
        pass
    p = pick(same or rows, forms_for(value), allow_other=allow_other)
    return p.text


class Ledger:
    """What was tried on each field in THIS run: (field key, query) -> outcome. Never type the same query twice; the AI is shown the trail."""

    def __init__(self) -> None:
        self.tried: dict[str, dict[str, str]] = {}

    def seen(self, key: str, query: str) -> bool:
        return norm(query) in self.tried.get(key, {})

    def note(self, key: str, query: str, outcome: str) -> None:
        self.tried.setdefault(key, {})[norm(query)] = outcome

    def trail(self, key: str) -> str:
        return "; ".join(f"{q!r}: {o}" for q, o in self.tried.get(key, {}).items())[:300]



def skill_row(texts: list[str], skill: str) -> str:
    """The row that IS this skill in a skills search list (Workday "Type to Add Skills"). Unlike facts (a school: several fitting rows =
    ambiguous = never pick), a skill list holds variants of the same skill, and any row that names exactly that skill is right:
    exact name > the name plus a note in brackets ("Python (Programming Language)") > the shortest row that STARTS with the skill as a
    whole word ("Python Scripting"). A row that only mentions it later ("Certified Python Developer") is never taken. "" = none fits."""
    def n(x: str) -> str:
        return re.sub(r"[^a-z0-9+#.]+", " ", str(x).lower()).strip()

    want = n(skill)
    if not want:
        return ""
    rows = [t for t in texts if str(t).strip()]
    for t in rows:
        if n(t) == want:
            return t
    for t in rows:
        if n(re.sub(r"\s*\([^)]*\)\s*", " ", t)) == want:
            return t
    # a longer row only when the extra words are generic ("Python Scripting"), never a product / different thing ("SQL Server", "Python Django")
    generic = {"programming", "language", "languages", "scripting", "script", "development", "developer", "basics", "fundamentals", "coding",
               "concepts", "skills", "knowledge", "and", "general", "applications", "application", "techniques", "algorithms", "modeling", "modelling"}
    starts = [t for t in rows if re.match(rf"{re.escape(want)}(\s|$)", n(t))
              and set(n(re.sub(r"\s*\([^)]*\)\s*", " ", t))[len(want):].split()) <= generic]
    return min(starts, key=lambda t: (len(n(t)), t)) if starts else ""
