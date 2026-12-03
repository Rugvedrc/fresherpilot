"""Reading a whole job post without paying for its filler.

split(text, limit) -> (first, rest)
  first = what the first AI check reads: opening + end + every contact-shaped sentence + the most informative sentences, up to `limit`
  rest  = EVERY other sentence, in order, except proven boilerplate (word for word in 3+ different roles of one company). Read once, by
          the second check, before a decision is final.
Nothing useful is sent twice and nothing useful stays unread.

No keyword list decides. Contacts are found by SHAPE (an address, a number, a link: any domain ending, any wording around it); the value of
a sentence comes from a small model trained on the owner's own history (`scripts/train_jd.py`: sentences the AI quoted as its evidence).
The model only RANKS (what is read first); it never drops a sentence (Dec 3: as a filter it threw away every unusual rule). The Worker mirrors this file (cloud/src/jd.js); both read jd_weights.json.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

WEIGHTS = Path(__file__).with_name("jd_weights.json")
HEAD, TAIL = 350, 350
SEG_MAX = 320

_W: dict[str, Any] = {}

# shapes, never wording. Any ending: .in .ai .co.in .technology ...
EMAIL = re.compile(r"[a-z0-9][a-z0-9._%+-]*@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,24}", re.I)
_AT = r"\s*(?:\(at\)|\[at\]|\{at\}|<at>|\(@\)|\[@\])\s*"
_DOT = r"\s*(?:\(dot\)|\[dot\]|\{dot\}|<dot>|\(\.\)|\[\.\]|\.)\s*"
EMAIL_HIDDEN = re.compile(r"[a-z0-9][a-z0-9._%+-]*" + _AT + r"[a-z0-9-]+(?:" + _DOT + r"[a-z0-9-]{2,24})+"
                          r"|[a-z0-9][a-z0-9._%+-]* at [a-z0-9-]+ dot [a-z]{2,24}(?: dot [a-z]{2,24})?", re.I)
PHONE = re.compile(r"(?<![0-9a-z/#.,])(?:\+?[0-9]{1,3}[ .-]?)?(?:\(0?[0-9]{2,5}\)[ .-]?)?[0-9](?:[ .-]?[0-9]){8,11}(?![0-9a-z%])", re.I)
LINK = re.compile(r"(?:https?://|www\.)[^\s<>\")]+|(?<![a-z0-9_@.])[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,24}/[^\s<>\")]+", re.I)
_TOKEN = re.compile(r"[a-z]+|[0-9]+")


def contacts(text: str) -> dict[str, list[str]]:
    t = str(text or "")
    phones = [m.group(0).strip() for m in PHONE.finditer(t) if 10 <= len(re.sub(r"[^0-9]", "", m.group(0))) <= 13
              and not re.fullmatch(r"([0-9]{6})[ .-]([0-9]{6})", m.group(0).strip())]   # a pay range
    return {"emails": list(dict.fromkeys([m.group(0) for m in EMAIL.finditer(t)] + [m.group(0) for m in EMAIL_HIDDEN.finditer(t)])),
            "phones": list(dict.fromkeys(phones)), "links": list(dict.fromkeys(m.group(0) for m in LINK.finditer(t)))}


def has_contact(seg: str) -> bool:
    c = contacts(seg)
    return bool(c["emails"] or c["phones"] or c["links"])


def clean(text: str) -> str:
    """Whitespace, bullets, rulers: free compression."""
    t = re.sub(r"[ \t\r ​]+", " ", str(text or ""))
    t = re.sub(r"[•●▪◦‣⁃*#=_~-]{3,}|[•●▪◦‣⁃]", " ", t)
    t = re.sub(r" *\n\s*", "\n", t)
    return re.sub(r" {2,}", " ", t).strip()


def segments(text: str) -> list[str]:
    out: list[str] = []
    for line in clean(text).split("\n"):
        for s in re.split(r"(?<=[a-z0-9)][.!?;]) +(?=[A-Z0-9])", line):
            s = s.strip()
            while len(s) > SEG_MAX:
                cut = s.rfind(" ", 0, SEG_MAX)
                cut = cut if cut > 80 else SEG_MAX
                out.append(s[:cut].strip())
                s = s[cut:].strip()
            if s:
                out.append(s)
    seen, uniq = set(), []
    for s in out:   # a sentence repeated inside one post
        k = " ".join(_TOKEN.findall(s.lower()))
        if len(k) > 30 and k in seen:
            continue
        seen.add(k)
        uniq.append(s)
    return uniq


def tokens(seg: str) -> set[str]:
    w = _TOKEN.findall(seg.lower())
    w = [x if not x.isdigit() else ("#1" if len(x) == 1 else "#2" if len(x) == 2 else "#4" if len(x) == 4 else "#n") for x in w]
    return set(w) | {w[i] + "_" + w[i + 1] for i in range(len(w) - 1)}


def fingerprint(seg: str) -> str:
    """FNV-1a (same as the Worker) of the sentence's letters and digits."""
    h = 0x811C9DC5
    for c in "".join(_TOKEN.findall(seg.lower())):
        h = ((h ^ ord(c)) * 0x01000193) & 0xFFFFFFFF
    return format(h, "08x")


def _weights() -> dict[str, Any]:
    if not _W:
        try:
            _W.update(json.loads(WEIGHTS.read_text(encoding="utf-8")))
            _W["boiler"] = set(_W.get("boiler") or [])
        except (OSError, ValueError):
            _W.update({"b": 0.0, "w": {}, "boiler": []})   # no model: plain order, nothing dropped
    return _W


def score(seg: str) -> float:
    m = _weights()
    t = tokens(seg)
    if not t:
        return m["b"] - 5.0
    return round(m["b"] + math.fsum(m["w"].get(x, 0) for x in sorted(t)) / math.sqrt(len(t)), 6)


def split(text: str, limit: int) -> tuple[str, str]:
    t = clean(text)
    segs = segments(t)
    if len(t) <= limit:
        return t.replace("\n", " / "), ""
    n = len(segs)
    pick: set[int] = set()
    used = 0

    def add(i: int) -> bool:
        nonlocal used
        if i in pick:
            return True
        if used + len(segs[i]) + 3 > limit:
            return False
        pick.add(i)
        used += len(segs[i]) + 3
        return True

    for rng, room in ((range(n), HEAD), (range(n - 1, -1, -1), TAIL)):   # opening and end
        got = 0
        for i in rng:
            if got + len(segs[i]) > room:
                break
            add(i)
            got += len(segs[i])
    for i in range(n):
        if has_contact(segs[i]):
            add(i)
            if i:
                add(i - 1)
    boiler = _weights()["boiler"]
    sc = [score(s) - (9.0 if fingerprint(s) in boiler else 0.0) for s in segs]
    for i in sorted(range(n), key=lambda i: (-sc[i], i)):
        add(i)
    rest = [i for i in range(n) if i not in pick and (has_contact(segs[i]) or fingerprint(segs[i]) not in boiler)]
    return _join(segs, sorted(pick)), _join(segs, rest)


def _join(segs: list[str], idx: list[int]) -> str:
    out, last = "", None
    for i in idx:
        out += ("" if last is None else " / " if i == last + 1 else " … ") + segs[i]
        last = i
    return out


def focus(text: str, limit: int) -> str:
    """The most informative `limit` characters of the whole post (tailoring, e-mails, essays)."""
    return split(text, limit)[0]
