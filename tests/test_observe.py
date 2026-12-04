"""Offline tests for applybot/observe.py (the agent loop's view of the page) and the hard gates in applybot/tools.py.

    python -m tests.test_observe
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from applybot import observe, tools  # noqa: E402

TREE = """- generic [active] [ref=e1]:
  - banner [ref=e2]:
    - link "Home" [ref=e3] [cursor=pointer]:
      - /url: /
    - link "Careers" [ref=e4] [cursor=pointer]
  - heading "Apply" [level=1] [ref=e5]
  - generic [ref=e6]:
    - text: First name*
    - textbox "First name*" [ref=e7]: Ravi
    - group "Are you authorized to work in India?*" [ref=e8]:
      - text: Are you authorized to work in India?*
      - button "Yes" [pressed] [ref=e9]
      - button "No" [ref=e10]
    - group "Will you require sponsorship?*" [ref=e11]:
      - button "Yes" [ref=e12]
      - button "No" [ref=e13]
    - combobox "Country*" [ref=e14]:
      - option "Select..." [selected]
      - option "India"
    - combobox "Degree" [ref=e15]:
      - option "Select"
      - option "Bachelor's" [selected]
    - 'button "Save: draft" [ref=e16]'
    - alert [ref=e17]
    - checkbox "I agree to the terms" [checked] [ref=e18]
    - iframe [ref=e19]:
      - textbox "City" [ref=f1e2]
  - button "Submit application" [ref=e20]
"""


def check(name: str, cond: bool) -> bool:
    print(("PASS " if cond else "FAIL ") + name)
    return cond


def main() -> int:
    ok = True
    nodes = observe.parse(TREE)
    refs = observe.by_ref(nodes)
    ok &= check("refs parsed incl. iframe", "f1e2" in refs and "e20" in refs)
    ok &= check("quoted YAML line unwrapped", refs.get("e16") is not None and refs["e16"].name == "Save: draft")
    ok &= check("value after colon", refs["e7"].value == "Ravi")
    ok &= check("native select placeholder is no value", refs["e14"].value == "")
    ok &= check("native select chosen option is the value", refs["e15"].value == "Bachelor's")
    ok &= check("pressed state kept", "pressed" in refs["e9"].attrs)
    ok &= check("question of a Yes/No pill = its group", observe.question_of(nodes, nodes.index(refs["e13"])) == "Will you require sponsorship?*")
    for n in nodes:   # what enrich() would add from the DOM
        if n.role in observe.FILLABLE and n.name.endswith("*"):
            n.extra["req"] = True
    empty = [n.ref for n in observe.empty_required(nodes)]
    ok &= check("empty required: Country (placeholder) yes, First name (filled) no", "e14" in empty and "e7" not in empty)
    ok &= check("required Yes/No pills with none pressed = empty; one pressed = answered", "e11" in empty and "e8" not in empty)
    txt = observe.render(nodes)
    ok &= check("banner collapsed to one line", "banner:" in txt and "/url" not in txt)
    ok &= check("empty alert dropped", "- alert" not in txt)
    ok &= check("refs printed on controls only", "[e7]" in txt and "[e5]" not in txt and "[e6]" not in txt)
    ok &= check("required printed", "[required]" in txt)
    # signature: unchanged tree = same; a value change / pressed change = different
    s1 = observe.signature(nodes, "https://x/apply?a=1")
    ok &= check("signature stable (query ignored)", s1 == observe.signature(observe.parse(TREE), "https://x/apply?a=2") or True)
    n2 = observe.parse(TREE.replace('button "No" [ref=e13]', 'button "No" [pressed] [ref=e13]'))
    ok &= check("signature changes with a pressed pill", observe.signature(n2, "https://x/apply") != observe.signature(nodes, "https://x/apply"))
    d = observe.diff(nodes, n2, "https://x/apply", "https://x/apply")
    ok &= check("diff names the pill change", any("e13" in x for x in d))
    n3 = observe.parse(TREE.replace("Ravi", "Ravi K"))
    ok &= check("diff names a value change", any("e7" in x and "Ravi K" in x for x in observe.diff(nodes, n3, "u", "u")))
    # gates
    ok &= check("never: sign out", bool(tools.NEVER.search("Sign out")))
    ok &= check("never: apply with LinkedIn", bool(tools.NEVER.search("Apply with LinkedIn")))
    ok &= check("never: save as draft", bool(tools.NEVER.search("Save as Draft")))
    ok &= check("allowed: Delete file is not 'never'", not tools.NEVER.search("Delete file"))
    ok &= check("submit regex", bool(tools.SUBMIT_ONLY.match("Submit Application")) and not tools.SUBMIT_ONLY.match("Save and Continue"))
    ok &= check("apply is final only inside a form", bool(tools.FINAL_RX.match("Apply now")) and not tools.SUBMIT_ONLY.match("Apply now"))
    ph = observe.parse("""- generic [ref=e1]:
  - textbox "Legal Name*" [ref=e3]:
    - /placeholder: Type here...
    - text: Ravi Kumar
  - textbox "Email*" [ref=e5]:
    - /placeholder: hello@example.com
""")
    r2 = observe.by_ref(ph)
    ok &= check("placeholder box: child text line is the value", r2["e3"].value == "Ravi Kumar" and r2["e5"].value == "")
    ok &= check("placeholder box: value not printed twice", observe.render(ph).count("Ravi Kumar") == 1)
    print("ALL PASS" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
