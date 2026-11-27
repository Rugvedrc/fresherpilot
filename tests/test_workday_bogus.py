"""Workday "autofill from resume" turns resume section headings into jobs; only those entries are deleted (Nov 26, Bristol Myers Squibb).

python -m tests.test_workday_bogus
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "github_reader"))

PAGE = """<!doctype html><html><body>
<div data-automation-id="workExperienceSection"><h3>Work Experience</h3>
 <div class="entry"><h4>Work Experience 1</h4><input data-fp="0.1" name="jobTitle" value="Site Reliability Engineer (Machine Learning)">
   <input data-fp="0.2" name="companyName" value="Smartborn"><button aria-label="Delete Work Experience 1" onclick="this.closest('.entry').remove()">Delete</button></div>
 <div class="entry"><h4>Work Experience 2</h4><input data-fp="0.3" name="jobTitle" value="TECHNICAL PROJECTS">
   <input data-fp="0.4" name="companyName" value=""><button aria-label="Delete Work Experience 2" onclick="this.closest('.entry').remove()">Delete</button></div>
 <div class="entry"><h4>Work Experience 3</h4><input data-fp="0.5" name="jobTitle" value="Associate Developer Intern">
   <input data-fp="0.6" name="companyName" value="Idyllic"><button aria-label="Delete Work Experience 3" onclick="this.closest('.entry').remove()">Delete</button></div>
</div></body></html>"""


def main() -> int:
    from playwright.sync_api import sync_playwright

    from applybot import workday

    fails = 0
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        page = b.new_page()
        page.set_content(PAGE)

        class Run:
            def __init__(self):
                self.page, self.logs = page, []

            def log(self, m):
                self.logs.append(m)

        run = Run()
        snap = {"fields": [{"id": f"0.{i}", "name": n, "label": "", "kind": "text", "value": page.eval_on_selector(f'[data-fp="0.{i}"]', "e => e.value")}
                           for i, n in ((1, "jobTitle"), (2, "companyName"), (3, "jobTitle"), (4, "companyName"), (5, "jobTitle"), (6, "companyName"))]}
        n = workday._delete_bogus_work(run, snap)
        titles = page.eval_on_selector_all("input[name=jobTitle]", "es => es.map(e => e.value)")
        for name, got, want in (("one entry deleted", n, 1), ("the section-heading entry is gone, both real jobs stay", titles,
                                                                ["Site Reliability Engineer (Machine Learning)", "Associate Developer Intern"])):
            ok = got == want
            fails += not ok
            print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
        snap["fields"] = [f for f in snap["fields"] if f["id"] not in ("0.3", "0.4")]
        ok = workday._delete_bogus_work(run, snap) == 0
        fails += not ok
        print(("ok   " if ok else "FAIL ") + "nothing more to delete when only real jobs are left")
        b.close()
    print("all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
