"""What the decider SEES each turn: the browser's own accessibility tree with a ref on every element (the same view Claude in Chrome's
read_page gives), cut down to what matters for filling a form.

Playwright's driver already builds this ("snapshotForAI": the aria tree with [ref=eN] stamps, iframes included as f1eN, open shadow
DOM included, refs stable while the element lives) and resolves a ref back to the element with the selector `aria-ref=eN`. This module:
  - reads it (`tree`), parses it (`parse`),
  - adds what the tree does not print but a form filler needs (required, the field's own error text, read-only, input type: `enrich`),
  - prints a compact version for the model (`render`): wrappers without meaning dropped, navigation/footer collapsed, long text cut,
    long option lists cut, refs shown only on elements that can be acted on,
  - compares two looks (`diff`) so the next turn is told what its actions changed, and gives a state signature (`signature`) that only
    stays the same when NOTHING changed (values, ticks, pressed state, errors, URL): the single stall detector of the loop.
Pure functions except `tree` / `enrich` (they read the page). No AI here.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

# roles a person can act on (a ref is printed for these only)
ACTIONABLE = {"textbox", "searchbox", "combobox", "listbox", "option", "checkbox", "radio", "switch", "spinbutton", "slider", "button", "link",
              "menuitem", "menuitemcheckbox", "menuitemradio", "tab", "treeitem", "gridcell"}
# roles that hold an answer
FILLABLE = {"textbox", "searchbox", "combobox", "listbox", "checkbox", "radio", "switch", "spinbutton", "slider"}
# containers that carry no meaning of their own: dropped, their children move up one level
WRAPPERS = {"generic", "none", "presentation", "group_unnamed", "rowgroup", "list", "listitem", "section", "article", "main", "region_unnamed",
            "form_unnamed", "document", "Section", "LabelText", "strong", "emphasis", "superscript", "subscript", "time", "mark", "code", "insertion",
            "deletion", "figure", "note", "paragraph_empty", "blockquote", "caption", "term", "definition"}
# page furniture: collapsed to one line (their links are rarely part of an application)
FURNITURE = {"navigation", "contentinfo", "banner", "complementary"}
KEEP_ATTRS = {"checked", "checked=mixed", "pressed", "pressed=mixed", "selected", "expanded", "disabled", "required", "invalid"}

_LINE = re.compile(r'^(?P<ind>\s*)- (?P<body>.*)$')
_HEAD = re.compile(r'^(?P<role>[A-Za-z][\w-]*)(?: "(?P<name>(?:[^"\\]|\\.)*)")?(?P<attrs>(?: \[[^\]]*\])*)(?P<rest>:.*)?$')
_ATTR = re.compile(r"\[([^\]]*)\]")


@dataclass
class Node:
    role: str
    name: str = ""
    ref: str = ""
    attrs: set = field(default_factory=set)
    value: str = ""
    depth: int = 0
    parent: int = -1          # index of the parent node in the list (-1 = top)
    extra: dict = field(default_factory=dict)   # from enrich(): required / error / readonly / type / tag / question

    @property
    def state(self) -> str:
        return " ".join(sorted(a for a in self.attrs if a in KEEP_ATTRS))


def tree(page, timeout: int = 10000) -> str:
    """The page's accessibility tree with refs (Playwright driver `snapshotForAI`, the same call Playwright MCP uses). '' when unavailable."""
    try:
        r = page._sync(page._impl_obj._channel.send("snapshotForAI", None, {"timeout": timeout}))
    except Exception:  # noqa: BLE001
        return ""
    if isinstance(r, dict):
        return str(r.get("full") or "")
    return str(r or "")


def _unquote(body: str) -> str:
    """Lines whose text holds ': ' are written as YAML strings ('button "Save: draft"'): unwrap them."""
    b = body.strip()
    if len(b) >= 2 and b[0] == "'" and (b.endswith("'") or b.endswith("':")):
        tail = ":" if b.endswith("':") else ""
        return b[1:len(b) - 1 - len(tail)].replace("''", "'") + tail
    if len(b) >= 2 and b[0] == '"' and (b.endswith('"') or b.endswith('":')):
        tail = ":" if b.endswith('":') else ""
        return b[1:len(b) - 1 - len(tail)].replace('\\"', '"') + tail
    return b


def parse(text: str) -> list[Node]:
    """The tree text -> a flat list of nodes (document order) with depth and parent index."""
    nodes: list[Node] = []
    stack: list[tuple[int, int]] = []   # (indent, node index)
    for raw in (text or "").splitlines():
        m = _LINE.match(raw)
        if not m:
            continue
        ind = len(m.group("ind"))
        body = _unquote(m.group("body"))
        if body.startswith("/"):        # "/url: ..." / "/placeholder: ..." properties of the parent
            if nodes and stack:
                key, _, val = body[1:].partition(":")
                nodes[stack[-1][1]].extra[key.strip()] = val.strip()[:200]
            continue
        h = _HEAD.match(body)
        if not h:
            continue
        attrs_raw = _ATTR.findall(h.group("attrs") or "")
        ref = next((a[4:] for a in attrs_raw if a.startswith("ref=")), "")
        attrs = {a for a in attrs_raw if not a.startswith("ref=") and not a.startswith("cursor=")}
        rest = (h.group("rest") or "")[1:].strip()
        name = (h.group("name") or "").replace('\\"', '"')
        while stack and stack[-1][0] >= ind:
            stack.pop()
        parent = stack[-1][1] if stack else -1
        nodes.append(Node(role=h.group("role"), name=name, ref=ref, attrs=attrs, value=rest, depth=len(stack), parent=parent))
        stack.append((ind, len(nodes) - 1))
    # A text box that has a placeholder prints its VALUE as a child line ("- /placeholder: Type here..." then "- text: Ravi"): Dec 5 OpenAI dry run,
    # Name / Email / Phone read as empty after every fill and the final-Submit gate refused 4 times. The child text is the box's value.
    for i, n in enumerate(nodes):
        if n.role in ("textbox", "searchbox", "combobox", "spinbutton") and not n.value:
            kid = next((x for x in nodes if x.parent == i and x.role == "text" and x.value), None)
            if kid is not None:
                n.value = kid.value
                kid.extra["absorbed"] = True
    # A custom select (a combobox BUTTON) draws its choice INSIDE itself: img "India" + "+91" (SmartRecruiters country code, Dec 5): that is its value.
    for i, n in enumerate(nodes):
        if n.role == "combobox" and not n.value:
            parts = []
            for j in range(i + 1, len(nodes)):
                if nodes[j].depth <= n.depth:
                    break
                x = nodes[j]
                if x.role in ("option", "listbox"):
                    parts = []
                    break   # a native select / an open list: handled below, not a drawn value
                t = (x.value or (x.name if x.role in ("img", "text", "generic", "paragraph") else "")).strip().strip('"')
                if t and t not in parts:
                    parts.append(t)
            if parts:
                n.value = " ".join(parts)[:120]
    # a native <select> prints no value: its choice is the child option marked [selected] (a placeholder row "Select..." is no choice)
    for i, n in enumerate(nodes):
        if n.role in ("combobox", "listbox") and not n.value:
            sel = [x for x in nodes if x.parent == i and x.role == "option" and "selected" in x.attrs]
            if sel and not PLACEHOLDER.match(sel[0].name or ""):
                n.value = "; ".join(x.name for x in sel)[:120]
    return nodes


PLACEHOLDER = re.compile(r"^\W*(select|choose|please (select|choose)|pick|--|none selected|search)\b|^\W*$", re.I)


# ------------------------------------------------------------------------------------------------ enrich: facts the tree does not print
_ENRICH_JS = """e => {
  const t = (e.getAttribute('type') || '').toLowerCase(), tag = e.tagName.toLowerCase();
  const req = !!(e.required || e.getAttribute('aria-required') === 'true' || (e.closest && e.closest('[aria-required=true]')));
  const inv = e.getAttribute('aria-invalid') === 'true';
  let err = '';
  const ids = ((e.getAttribute('aria-describedby') || '') + ' ' + (e.getAttribute('aria-errormessage') || '')).split(/\\s+/).filter(Boolean);
  for (const id of ids) { const d = e.ownerDocument.getElementById(id); const x = d && (d.innerText || d.textContent || '').trim();
    if (x && /error|invalid|required|must|please|enter|select|cannot|can't|too|only|format/i.test(x)) err += x + ' '; }
  if (!err) { const box = e.closest && e.closest('[data-automation-id^=formField],.form-group,.field,.form-field,[class*=field i],fieldset,li,.question');
    if (box) { const er = box.querySelector('[role=alert],[class*=error i]:not(input):not(select):not(textarea),[data-automation-id*=error i],.invalid-feedback');
      const x = er && (er.innerText || '').trim(); if (x && x.length < 200) err = x; } }
  const ro = !!(e.readOnly || e.getAttribute('aria-readonly') === 'true');
  // the QUESTION: Workday / many portals name the input "Search" and put the question in the form block's own label
  let q = '';
  // climb to the nearest form block that HAS a label (a search list sits in its own container inside the labelled block)
  const SEL = '[data-automation-id^=formField],.form-group,.form-field,.field,fieldset,.question,[class*=formField i],[data-automation-id=multiSelectContainer]';
  for (let blk = e.closest && e.closest(SEL), hops = 0; blk && hops < 4; blk = blk.parentElement && blk.parentElement.closest(SEL), hops++) {
    const l = blk.querySelector('label,legend,[data-automation-id*=label i]');
    const t = l && (l.innerText || l.textContent || '').replace(/\\s+/g, ' ').trim();
    if (t) { q = t.slice(0, 140); break; }
  }
  // a control with NO name of its own and no labelled block: the short text right before it or before one of its wrappers is its question
  // (Dec 5 DataArt "Level*": <div>Level*</div><div><div><input role=combobox></div></div>; the model saw an unnamed combobox and left it)
  // "named" = a NON-EMPTY name (DataArt's Level input has a <label for> whose text is empty: the browser names it "")
  const txt = x => ((x && (x.innerText || x.textContent)) || '').replace(/\\s+/g, ' ').trim();
  const named = (e.getAttribute('aria-label') || '').trim() || (e.getAttribute('title') || '').trim()
      || (e.getAttribute('aria-labelledby') || '').split(/\\s+/).map(id => txt(e.ownerDocument.getElementById(id))).join('')
      || [...(e.labels || [])].map(l => txt(l).replace(/choose from list|select( one)?|please select/ig, '').trim()).join('');
  // a <label for=id> pointing at an element that cannot be labelled (a <span>/<div> combobox: Select2, custom widgets): the browser ignores it,
  // the question is still that label (form lab: Select2 "Nationality" had no name and the no-question rule refused it)
  if (!q && !named && e.id) { const lf = e.ownerDocument.querySelector('label[for="' + CSS.escape(e.id) + '"]'); if (lf && txt(lf)) q = txt(lf).slice(0, 140); }
  // its own <label> is the question even when the browser's name is empty (an <input type=button> is named by its VALUE, not its label:
  // DataArt's "Level*" list)
  // a name that says nothing about the question ("Month" / "Year" of a split date, "Search", "Select one"): look for the question too
  // (form lab: the MM / YYYY boxes of "Start date of your most recent job" were filled with the date of BIRTH)
  const generic = /^(month|year|day|mm|yyyy|dd|search|select( one)?|choose|type to search|enter text)\\*?$/i.test(String(named).trim());
  if (!q && named && !generic && e.labels && e.labels.length) q = [...e.labels].map(txt).join(' ').replace(/\\s+/g, ' ').trim().slice(0, 140);
  if (!q && (!named || generic)) {
    const CTRL = 'input:not([type=hidden]),select,textarea,button,[role=combobox],[role=textbox],[role=checkbox],[role=radio]';
    let stop = false;
    for (let a = e, h = 0; a && h < 7 && !q && !stop; a = a.parentElement, h++) {
      for (let s = a.previousElementSibling; s; s = s.previousElementSibling) {   // empty / hidden siblings (a hidden input, an icon) are skipped
        const vis = x => !!(x.offsetWidth || x.offsetHeight || x.getClientRects().length) && x.getAttribute('aria-hidden') !== 'true';
        if ((s.matches(CTRL) && vis(s)) || [...s.querySelectorAll(CTRL)].some(vis)) { stop = true; break; }   // hidden controls (Select2's own <select>) do not count
        if (!vis(s)) continue;
        const t = (s.innerText || '').replace(/\\s+/g, ' ').trim();
        if (!t) continue;
        if (t.length <= 80) q = t; else stop = true;
        break;
      }
    }
  }
  // what a search / chip list HOLDS: its input stays empty, the choice is a chip next to it
  let chips = [];
  const cont = e.closest && e.closest('[data-automation-id=multiSelectContainer],[class*=multi i][class*=select i],[class*=tag-input i],[class*=chips i],[class*=token i]');
  if (cont) chips = [...cont.querySelectorAll('[data-automation-id=selectedItem],[class*=chip i]:not(input),[class*=tag i]:not(input):not([class*=input i]),[class*=token i]:not(input)')]
      .map(x => (x.innerText || '').replace(/\\s+/g, ' ').trim()).filter(x => x && x.length < 120).slice(0, 12);
  const multi = !!(e.multiple || (e.closest && e.closest('[data-automation-id=multiSelectContainer]')));
  return {tag, type: t, req, inv, err: err.trim().slice(0, 160), ro, ph: (e.getAttribute('placeholder') || '').slice(0, 60),
          wd: e.getAttribute('data-automation-id') || '', multi, max: e.maxLength > 0 && e.maxLength < 1000 ? e.maxLength : 0, q, chips,
          ce: e.isContentEditable ? (e.innerText || '').trim().slice(0, 200) : null};
}"""


def enrich(page, nodes: list[Node], limit: int = 300) -> None:   # Workday My Experience has >120 fields (Dec 5 Genpact: the education block at the bottom lost its questions)
    """For every fillable element: required / error text / read-only / input type (one small read per element; ~3-6 ms each)."""
    n = 0
    for nd in nodes:
        if nd.role not in FILLABLE or not nd.ref:
            continue
        n += 1
        if n > limit:
            break
        try:
            nd.extra.update(page.locator(f"aria-ref={nd.ref}").evaluate(_ENRICH_JS, timeout=1500) or {})
        except Exception:  # noqa: BLE001
            continue
    for nd in nodes:
        q = str(nd.extra.get("q") or "")
        if nd.role in FILLABLE and re.search(r"\*\s*$", (nd.name or "") + " " + q):   # a name / question ending in '*' = required on most portals
            nd.extra["req"] = True
        if nd.extra.get("chips") and not nd.value:   # a search list's choice is its chips
            nd.value = "; ".join(nd.extra["chips"])[:160]
        if nd.extra.get("ce") and not nd.value:   # a rich-text box (contenteditable) holds its text as children, not as a value: our own
            nd.value = str(nd.extra["ce"])[:200]   # 'required field empty' gate refused Submit 5 times on a filled one (form lab)


def question_of(nodes: list[Node], i: int) -> str:
    """The question a control answers: its own name, else the name of the nearest named group / radiogroup / fieldset above it."""
    nd = nodes[i]
    if nd.extra.get("q") and (not nd.name or re.match(r"^(search|select|type|enter)", nd.name, re.I)):
        return str(nd.extra["q"])
    if nd.role not in ("radio", "button", "option") and nd.name:
        return nd.name
    p = nd.parent
    while p >= 0:
        q = nodes[p]
        if q.role in ("group", "radiogroup", "listbox", "dialog", "form", "region") and q.name:
            return q.name
        p = q.parent
    return nd.name


def mark_blocks(nodes: list[Node]) -> None:
    """Repeated sections (work experience 1..N, education 1..N) are often plain boxes with no heading of their own: the model then sees one long
    list of 'Job Title, Company, Month, Year' and loses count. Sibling containers that hold the SAME questions (2+ fillable fields) are numbered:
    extra['block'] = (k, n, first question)."""
    kids: dict[int, list[int]] = {}
    for i, n in enumerate(nodes):
        kids.setdefault(n.parent, []).append(i)

    def fields_under(i: int) -> tuple:
        return tuple(_norm(nodes[j].extra.get("q") or nodes[j].name)[:30] for j in _descendants(nodes, i) if nodes[j].role in FILLABLE)

    for p, ch in kids.items():
        sigs = [(i, fields_under(i)) for i in ch if nodes[i].role not in FILLABLE and nodes[i].role not in ("option",)]
        groups: dict[tuple, list[int]] = {}
        for i, s in sigs:
            if len(s) >= 2:
                groups.setdefault(s, []).append(i)
        for s, members in groups.items():
            if len(members) >= 2 or (len(members) == 1 and any(re.match(r"^add\b", (nodes[j].name or ""), re.I) for j in ch if nodes[j].role == "button")
                                     and len(s) >= 3):
                for k, i in enumerate(members):
                    nodes[i].extra["block"] = (k + 1, len(members), s[0] if s else "")


# ------------------------------------------------------------------------------------------------ render: the compact view for the model
def form_dialogs(nodes: list[Node]) -> list[int]:
    """Indexes of open dialogs that hold form fields (the application form drawn as a modal). Cookie / info dialogs without fields are not."""
    return [i for i, n in enumerate(nodes) if n.role in ("dialog", "alertdialog") and any(nodes[j].role in FILLABLE for j in _descendants(nodes, i))]


def _sub(nodes: list[Node], keep: list[int]) -> list[Node]:
    """The nodes at `keep` (tree order) as their own list, parents re-indexed (a parent outside the list = top level)."""
    pos = {i: k for k, i in enumerate(keep)}
    out = []
    for i in keep:
        n = nodes[i]
        out.append(Node(role=n.role, name=n.name, ref=n.ref, attrs=n.attrs, value=n.value, depth=n.depth, parent=pos.get(n.parent, -1), extra=n.extra))
    return out


def render(nodes: list[Node], max_chars: int = 9000, max_options: int = 25) -> str:
    """Compact tree text. While an application form is open as a DIALOG, the dialog comes first and whole; the page behind it follows in the
    space left, marked as covered (Dec 5 DataArt: the job text filled the 9,000 chars, the dialog's Level / upload / Send never reached the model,
    and it pressed "Apply for the job" behind the dialog)."""
    dl = form_dialogs(nodes)
    if not dl:
        return _render_all(nodes, max_chars, max_options)
    inside: set[int] = set()
    for i in dl:
        inside.add(i)
        inside.update(_descendants(nodes, i))
    head = "- [an application dialog is open: answer and press ONLY its own fields and buttons; the page behind it is covered]\n"
    top = _render_all(_sub(nodes, sorted(inside)), max(max_chars - 1500, 4000), max_options)
    rest_budget = max_chars - len(top) - len(head) - 80
    rest = ""
    if rest_budget > 400:
        rest = _render_all(_sub(nodes, [i for i in range(len(nodes)) if i not in inside]), rest_budget, max_options)
    behind = "\n- (the page behind the dialog, covered:)\n" + "\n".join("  " + x for x in rest.splitlines()) if rest else ""
    return head + top + behind


def _render_all(nodes: list[Node], max_chars: int = 9000, max_options: int = 25) -> str:
    """Compact tree text. Wrappers dropped (children move up), furniture collapsed, refs only on actionable elements, values and states kept."""
    out: list[tuple[int, str, bool]] = []   # (depth, text, important)
    try:
        mark_blocks(nodes)
    except Exception:  # noqa: BLE001
        pass
    shown_depth: dict[int, int] = {}
    skip_under: set[int] = set()
    opt_count: dict[int, int] = {}
    for i, nd in enumerate(nodes):
        p = nd.parent
        if p in skip_under:
            skip_under.add(i)
            continue
        base = shown_depth.get(p, -1) + 1 if p >= 0 else 0
        role = nd.role
        if nd.extra.get("absorbed"):   # already printed as its text box's value
            shown_depth[i] = base
            continue
        if role in FURNITURE and not any(nodes[j].role in FILLABLE for j in _descendants(nodes, i)):
            acts = [nodes[j] for j in _descendants(nodes, i) if nodes[j].role in ("button", "link") and nodes[j].name][:6]
            label = f"{role}" + (f' "{nd.name[:40]}"' if nd.name else "") + (": " + ", ".join(f'{a.role} "{a.name[:28]}" [{a.ref}]' for a in acts) if acts else "")
            out.append((base, label + (" ..." if len(acts) == 6 else ""), False))
            shown_depth[i] = base
            skip_under.add(i)
            continue
        if nd.extra.get("block"):
            k, n_, _q = nd.extra["block"]
            out.append((base, f"block {k} of {n_} (one entry per block)" + (f": {nd.name[:60]}" if nd.name else ""), True))
            shown_depth[i] = base
            continue
        wrapper = (role in WRAPPERS or (role in ("group", "region", "form") and not nd.name) or (role == "paragraph" and not nd.value and not nd.name)
                   or (role == "img" and not nd.name))
        if wrapper and not nd.value:
            shown_depth[i] = base - 1
            continue
        if role in ("alert", "status") and not nd.value and not nd.name and not any(nodes[j].value or nodes[j].name for j in _descendants(nodes, i)):
            shown_depth[i] = base - 1   # an empty live region (most forms keep one per field): nothing to say
            continue
        if wrapper:
            role = "text"   # a wrapper that holds text (a question written in a <div>) is just text
        if role == "option":
            opt_count[p] = opt_count.get(p, 0) + 1
            if opt_count[p] > max_options:
                if opt_count[p] == max_options + 1:
                    rest = sum(1 for x in nodes if x.parent == p and x.role == "option") - max_options
                    out.append((base, f"... (+{rest} more options; fill with the wanted text and the system searches the list)", True))
                shown_depth[i] = base
                continue
        txt = role
        if nd.name:
            txt += f' "{nd.name[:150]}"'
        ex = nd.extra
        q = str(ex.get("q") or "")
        if q and role in FILLABLE and (not _norm(nd.name) or (_norm(q) != _norm(nd.name) and _norm(nd.name) not in _norm(q))):   # "" is in every q
            txt += f' (question: "{q[:120]}")'
        attrs = sorted(a for a in nd.attrs if a in KEEP_ATTRS)
        if role in FILLABLE:
            if ex.get("req"):
                attrs.append("required")
            if ex.get("ro"):
                attrs.append("read-only")
            if ex.get("type") in ("file", "date", "number", "email", "tel", "password", "month"):
                attrs.append(f"type={ex['type']}")
            if ex.get("multi"):
                attrs.append("multi-select")
            if ex.get("max"):
                attrs.append(f"max {ex['max']} chars")
            if ex.get("ph") and not nd.value:
                attrs.append(f'placeholder "{ex["ph"][:40]}"')
            if ex.get("inv") or ex.get("err"):
                attrs.append("INVALID" + (f': {ex["err"][:120]}' if ex.get("err") else ""))
            if ex.get("hint") and _norm(ex["hint"]) != _norm(nd.value):
                attrs.append(f'profile answer: "{str(ex["hint"])[:80]}"')
        if attrs:
            txt += " " + " ".join(f"[{a}]" for a in attrs)
        if nd.ref and role in ACTIONABLE:
            txt += f" [{nd.ref}]"
        if nd.value:
            v = nd.value
            lim = 220 if role in ("text", "paragraph", "heading", "alert", "status") else 90
            txt += ": " + (v[:lim] + ("..." if len(v) > lim else ""))
        elif role in ("textbox", "searchbox", "combobox", "spinbutton") and not nd.value:
            txt += " (empty)"
        if role in ("link",) and ex.get("url") and not nd.name:
            txt += f" -> {ex['url'][:60]}"
        important = role in ACTIONABLE or role in ("alert", "heading", "dialog", "alertdialog", "status") or "INVALID" in txt
        out.append((base, txt, important))
        shown_depth[i] = base
    lines = ["  " * max(d, 0) + "- " + t for d, t, _imp in out]
    text = "\n".join(lines)
    if len(text) <= max_chars:
        return text
    # too long: keep every actionable / heading / alert line and the text lines right next to them (questions sit next to their controls)
    keep = [False] * len(out)
    for k, (_d, _t, imp) in enumerate(out):
        if imp:
            for j in range(max(0, k - 2), min(len(out), k + 2)):
                keep[j] = True
    lines = []
    gap = False
    for k, (d, t, _imp) in enumerate(out):
        if keep[k]:
            lines.append("  " * max(d, 0) + "- " + (t if len(t) < 260 else t[:260] + "..."))
            gap = False
        elif not gap:
            lines.append("  " * max(d, 0) + "- ...")
            gap = True
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars] + "\n- ... (page continues: scroll down to see the rest)"
    return text


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(t or "").lower()).strip()


def _descendants(nodes: list[Node], i: int) -> list[int]:
    out = []
    d = nodes[i].depth
    for j in range(i + 1, len(nodes)):
        if nodes[j].depth <= d:
            break
        out.append(j)
    return out


# ------------------------------------------------------------------------------------------------ compare two looks
def by_ref(nodes: list[Node]) -> dict[str, Node]:
    return {n.ref: n for n in nodes if n.ref}


def alerts(nodes: list[Node]) -> list[str]:
    out = []
    for n in nodes:
        if n.role in ("alert", "alertdialog") and (n.value or n.name):
            out.append((n.value or n.name)[:200])
        elif n.role in FILLABLE and (n.extra.get("err")):
            out.append(f'{(n.name or "field")[:60]}: {n.extra["err"][:140]}')
    return out


def signature(nodes: list[Node], url: str) -> str:
    """Changes when ANYTHING a person would notice changes: URL, any control's value / tick / pressed / expanded state, errors, which
    controls exist. The same signature twice in a row = the last turn changed nothing."""
    parts = [re.sub(r"[?#].*$", "", url or "")]
    for n in nodes:
        if n.role in ACTIONABLE:   # options too: scrolling an open list that draws only some rows IS a change
            parts.append(f"{n.role}|{n.name[:60]}|{n.state}|{n.value[:60]}")
        elif n.role in ("alert", "heading", "dialog", "alertdialog"):
            parts.append(f"{n.role}|{(n.name or n.value)[:80]}")
    parts += alerts(nodes)
    return hashlib.sha1("\n".join(parts).encode("utf-8", "ignore")).hexdigest()[:16]


def diff(old: list[Node], new: list[Node], old_url: str, new_url: str) -> list[str]:
    """What changed between two looks, in words (shown to the model as the result of its last actions)."""
    out: list[str] = []
    if re.sub(r"#.*$", "", old_url or "") != re.sub(r"#.*$", "", new_url or ""):
        out.append(f"the page address changed to {new_url[:120]}")
    o, n = by_ref(old), by_ref(new)
    gone = [x for r, x in o.items() if r not in n and x.role in FILLABLE]
    came = [x for r, x in n.items() if r not in o and x.role in FILLABLE]
    for r, x in n.items():
        y = o.get(r)
        if not y or x.role not in FILLABLE | {"button"}:
            continue
        if x.value != y.value:
            out.append(f'{x.role} "{x.name[:50]}" [{r}] now shows {x.value[:60]!r}' + (f" (was {y.value[:40]!r})" if y.value else ""))
        elif x.state != y.state:
            out.append(f'{x.role} "{x.name[:50]}" [{r}] is now [{x.state or "not checked/pressed"}]')
    if came:
        out.append(f"{len(came)} new field(s) appeared: " + ", ".join(f'"{x.name[:30]}" [{x.ref}]' for x in came[:8]))
    if gone:
        out.append(f"{len(gone)} field(s) disappeared")
    oa, na = set(alerts(old)), alerts(new)
    new_alerts = [a for a in na if a not in oa]
    if new_alerts:
        out.append("NEW ERRORS / MESSAGES: " + " | ".join(new_alerts[:5]))
    elif na and not out:
        out.append("errors still shown: " + " | ".join(na[:4]))
    od = any(x.role in ("dialog", "alertdialog") for x in old)
    nd = any(x.role in ("dialog", "alertdialog") for x in new)
    if od != nd:
        out.append("a dialog " + ("opened" if nd else "closed"))
    return out


def dialog_open(nodes: list[Node]) -> bool:
    return any(n.role in ("dialog", "alertdialog") and any(nodes[j].role in ACTIONABLE for j in _descendants(nodes, i)) for i, n in enumerate(nodes))


def empty_required(nodes: list[Node]) -> list[Node]:
    """Required controls that hold nothing yet (text boxes / lists without a value, a required checkbox not ticked, a required radio
    group with no radio checked)."""
    out = []
    groups_done: set[int] = set()
    for i, n in enumerate(nodes):
        # a REQUIRED question answered with toggle buttons (Ashby / Lever Yes-No pills): none pressed = unanswered (Dec 4, OpenAI: Submit was
        # pressed with two pill questions open because pills are buttons, not fields)
        if n.role in ("group", "radiogroup") and re.search(r"\*\s*$", n.name or ""):
            kids = [x for x in nodes if x.parent == i]
            pills = [x for x in kids if x.role == "button"]
            if 2 <= len(pills) <= 6 and len(pills) == len([x for x in kids if x.role in ACTIONABLE]) and not any(
                    a in x.attrs for x in pills for a in ("pressed", "checked", "selected")):
                out.append(n)
            continue
        if n.role not in FILLABLE or not n.extra.get("req") or n.extra.get("ro") or "disabled" in n.attrs:
            continue
        if n.role == "radio":
            g = n.parent
            if g in groups_done:
                continue
            groups_done.add(g)
            sib = [x for x in nodes if x.parent == g and x.role == "radio"] or [n]
            if not any("checked" in x.attrs for x in sib):
                out.append(n)
            continue
        if n.role in ("checkbox", "switch"):
            if "checked" not in n.attrs:
                out.append(n)
            continue
        if n.extra.get("type") == "file":
            continue
        v = (n.value or "").strip()
        if not v or PLACEHOLDER.match(v):
            out.append(n)
    return out
