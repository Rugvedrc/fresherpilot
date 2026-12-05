"""Mock career portals for testing the apply agent WITHOUT any real site.

    python -m tests.mock_portals.server        # serves http://127.0.0.1:8765

Pages (all take ?v=1|2: v=2 renames every label, reorders fields, wraps things differently, so a hard-coded rule breaks):
  /wd                  Workday-style 6 step application (loading shell, listbox buttons, search typeaheads, repeatable work blocks, date spinbuttons, review)
  /g/<name>            one-form widget pages: native, listbox, college (college=exact|alias|other), virtual, multi, overlay, shadow, iframe, naukri
  POST /submit?site=X  stores what the page sent; GET /__result?site=X returns it; /__reset clears
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).parent
RESULTS: dict[str, dict] = {}
CITIES = ["Pune", "Mumbai", "Nagpur", "Nashik", "Thane", "Kolhapur", "Solapur", "Amravati", "Jalgaon", "Latur", "Nanded", "Akola", "Dhule", "Sangli", "Satara",
          "Indore", "Bhopal", "Jabalpur", "Gwalior", "Ujjain", "Jaipur", "Jodhpur", "Udaipur", "Kota", "Ajmer", "Surat", "Vadodara", "Rajkot", "Ahmedabad", "Bhavnagar",
          "Chennai", "Coimbatore", "Madurai", "Trichy", "Salem", "Bangalore", "Mysore", "Hubli", "Belgaum", "Mangalore", "Hyderabad", "Warangal", "Vijayawada", "Guntur", "Kochi"]
KINDS = ["Government Engineering College", "Institute of Technology", "College of Engineering", "Polytechnic", "University", "Institute of Management", "Science College"]


def colleges(variant: str) -> list[str]:
    rows = [f"{k}, {c}" for c in CITIES for k in KINDS]
    rows += ["Indian Institute of Technology Bombay", "Indian Institute of Technology Madras", "National Institute of Technology Surathkal", "Savitribai Phule Pune University",
             "Dr. Babasaheb Ambedkar Marathwada University", "MIT Academy of Engineering", "Vellore Institute of Technology", "Other", "Other - India"]
    if variant == "exact":
        rows.append("Government Engineering College, Chhatrapati Sambhajinagar")
    elif variant == "alias":
        rows = [r for r in rows if r != "Government Engineering College, Aurangabad"] + ["Government Engineering College, Aurangabad"]
    else:   # other: neither the exact name nor the old city name exists
        rows = [r for r in rows if "Aurangabad" not in r and "Sambhajinagar" not in r]
    return sorted(set(rows))


def page(body_js: str, title: str, q: dict) -> bytes:
    kit = (HERE / "widgets.js").read_text(encoding="utf-8")
    colleges_json = json.dumps(colleges((q.get("college") or ["exact"])[0]))
    delay = int((q.get("delay") or ["0"])[0])
    html = f"""<!doctype html><html><head><meta charset="utf-8"><title>{title}</title></head><body style="font-family:sans-serif;max-width:760px;margin:20px auto">
<div id="app"><div role="progressbar" aria-busy="true" id="spin">Loading...</div></div>
<script>{kit}
const COLLEGES = {colleges_json};
const DELAY = {delay};
setTimeout(() => {{ document.getElementById('spin').remove(); try {{ (function(){{ {body_js} }})(); }} catch (e) {{ document.getElementById('app').textContent = 'JS error ' + e; }} }}, DELAY);
</script></body></html>"""
    return html.encode("utf-8")


def nav_js() -> str:
    return """
const app = document.getElementById('app');
function step(n, title, build, last) {
  app.innerHTML = ''; FP.required = {};
  app.append(el('h1', { text: title }), el('div', { id: 'errors', role: 'alert' }), el('p', { text: 'Step ' + n + ' of 6' }));
  const form = el('div'); build(form); app.append(form);
  const b = el('button', { type: 'button', 'data-automation-id': last ? 'bottom-navigation-next-button' : 'pageFooterNextButton', text: last ? 'Submit' : 'Save and Continue' });
  b.addEventListener('click', async () => { if (!validate()) return; if (last) { await postResult('wd'); app.innerHTML = '<h1>Application submitted</h1><p>Thank you for applying.</p>'; } else go(n + 1); });
  app.append(b);
}
"""


def wd_js(v: str) -> str:
    # v2 changes wording and field order; the answers needed stay the same
    L = (lambda a, b: b if v == "2" else a)
    return nav_js() + f"""
const MONTHS = ['January','February','March','April','May','June','July','August','September','October','November','December'];
const SOURCES = ['Job Board','LinkedIn','Company Website','Referral','Campus','Social Media','Other'];
const STATES = ['Andhra Pradesh','Goa','Gujarat','Karnataka','Kerala','Maharashtra','Tamil Nadu','Telangana','Delhi'];
const SKILLS = ['Python','Java','SQL','Machine Learning','Deep Learning','PyTorch','TensorFlow','FastAPI','Docker','Git','JavaScript','Pandas','NumPy','Scikit-learn'];
const works = [];
const steps = {{
1: (f) => {{ const a = [
  typeaheadField({L("'How Did You Hear About Us?'", "'Source of application'")}, 'source', true, SOURCES, {{ maxRows: 20 }}),
  listboxField({L("'Country'", "'Country / Region of residence'")}, 'country', true, ['United States','India','Germany','United Kingdom','Singapore']),
  textField('First Name', 'first_name', true), textField('Last Name', 'last_name', true), textField('Email', 'email', true, 'email'),
  listboxField('Phone Device Type', 'phone_type', true, ['Mobile','Home','Work']), textField('Phone Number', 'phone', true, 'tel'),
  textField('City', 'city', true), listboxField('State', 'state', true, STATES)];
  (({'1' if v != '2' else '2'}) === 2 ? a.reverse() : a).forEach(x => f.append(x)); }},
2: (f) => {{ f.append(el('h2', {{ text: 'Work Experience' }}));
  const wl = el('div'); const addWork = () => {{ const n = works.length; const k = 'w' + n; works.push(k);
    const b = el('div', {{ class: 'workblock' }}); b.style.border = '1px solid #ccc'; b.style.padding = '6px';
    [textField('Job Title', k + '_title', n === 0), textField('Company', k + '_company', n === 0), dateField('From', k + '_from', n === 0), dateField('To', k + '_to', false)].forEach(x => b.append(x)); wl.append(b); }};
  addWork(); f.append(wl); const ab = el('button', {{ type: 'button', text: 'Add Work Experience' }}); ab.addEventListener('click', addWork); f.append(ab);
  f.append(el('h2', {{ text: 'Education' }}));
  const el_ = el('div'); const edus = []; const addEdu = () => {{ const n = edus.length; const k = n === 0 ? '' : 'e' + n + '_'; edus.push(k);
    const b = el('div', {{ class: 'edublock' }}); b.style.border = '1px solid #ccc'; b.style.padding = '6px';
    [typeaheadField({L("'School or University'", "'Institution attended'")}, k + 'school', n === 0, COLLEGES, {{ maxRows: 60 }}),
     listboxField('Degree', k + 'degree', n === 0, ['High School','Diploma',"Bachelor's Degree","Master's Degree",'Doctorate','Other']),
     typeaheadField('Field of Study', k + 'field', n === 0, ['Computer Science','Information Technology','Electronics','Mechanical','Civil','Mathematics','Science'], {{ maxRows: 10 }}),
     textField('Overall Result (GPA)', k + 'gpa', false)].forEach(x => b.append(x)); el_.append(b); }};
  addEdu(); f.append(el_); const ae = el('button', {{ type: 'button', text: 'Add Education' }}); ae.addEventListener('click', addEdu); f.append(ae);
  f.append(el('h2', {{ text: 'Skills' }})); f.append(typeaheadField('Skills', 'skills', false, SKILLS, {{ multi: true, maxRows: 14 }}));
  f.append(fileField('Resume/CV', 'resume', true)); }},
3: (f) => {{
  f.append(radioField({L("'Are you legally authorized to work in India?'", "'Do you have the right to work in India without sponsorship?'")}, 'authorized', true, ['Yes','No']));
  f.append(listboxField({L("'Will you now or in the future require visa sponsorship?'", "'Do you need an employer visa sponsorship?'")}, 'sponsorship', true, ['Yes','No']));
  f.append(listboxField('Have you previously worked for this company or its subsidiaries?', 'prior', true, ['Yes','No']));
  f.append(listboxField('Are you willing to relocate?', 'relocate', true, ['Yes','No']));
  f.append(areaField('Why do you want to join us?', 'why', false)); }},
4: (f) => {{
  f.append(listboxField('Gender', 'gender', true, ['Male','Female','Non-binary','I do not wish to answer']));
  f.append(listboxField('Race/Ethnicity', 'race', true, ['Asian (Not Hispanic or Latino) (United States of America)','Hispanic or Latino','White','Black or African American','Two or More Races','I do not wish to answer']));
  f.append(listboxField('Veteran Status', 'veteran', true, ['I am a protected veteran','I am not a protected veteran','I do not wish to answer']));
  f.append(checkField('I have read and accept the privacy terms', 'terms', true)); }},
5: (f) => {{
  f.append(listboxField('Disability Status', 'disability', true, ['Yes, I have a disability, or have had one in the past','No, I do not have a disability and have not had one in the past','I do not want to answer']));
  f.append(textField('Name', 'sig_name', true)); f.append(dateField('Date', 'sig_date', true)); }},
6: (f) => {{ f.append(el('p', {{ text: 'Please review your application and press Submit.' }})); }},
}};
function go(n) {{ step(n, ['','My Information','My Experience','Application Questions','Voluntary Disclosures','Self Identify','Review'][n], steps[n], n === 6); }}
go(1);
"""


def gallery_js(name: str, v: str) -> str:
    base = nav_js().split("function step")[0] + """
function single(title, build, site) {
  app.append(el('h1', { text: title }), el('div', { id: 'errors', role: 'alert' })); const f = el('div'); build(f); app.append(f);
  const b = el('button', { type: 'button', text: 'Submit application' });
  b.addEventListener('click', async () => { if (!validate()) return; await postResult(site); app.innerHTML = '<h1>Application submitted</h1>'; }); app.append(b);
}
const COUNTRIES = ['Afghanistan','Australia','Bangladesh','Germany','India','Indonesia','Italy','Japan','Nepal','Sri Lanka','United States'];
const NOTICE = ['Immediate','15 days','30 days','60 days','90 days'];
"""
    pages = {
        "native": "single('Native selects', (f) => { f.append(selectField('Country', 'country', true, COUNTRIES), selectField('Notice period', 'notice', true, NOTICE), selectField('Highest education', 'degree', true, ['10th','12th',\"Bachelor's\",\"Master's\",'PhD'])); }, 'native');",
        "listbox": "single('Listbox buttons', (f) => { f.append(listboxField('Country', 'country', true, COUNTRIES), listboxField('Are you authorized to work in India?', 'authorized', true, ['Yes','No']), listboxField('Notice period', 'notice', true, NOTICE)); }, 'listbox');",
        "college": "single('College search', (f) => { f.append(typeaheadField('College / University', 'school', true, COLLEGES, { maxRows: 60 })); }, 'college');",
        "college_live": "single('College live search', (f) => { f.append(typeaheadField('College name', 'school', true, COLLEGES, { maxRows: 40, live: true })); }, 'college_live');",
        "virtual": "single('Long virtualized list', (f) => { f.append(listboxField('College', 'school', true, COLLEGES, { virtual: true })); }, 'virtual');",
        "multi": "single('Chip multiselect', (f) => { f.append(typeaheadField('Skills', 'skills', true, ['Python','Java','SQL','Machine Learning','Docker','Git','FastAPI','Pandas'], { multi: true, maxRows: 8 })); }, 'multi');",
        # Nov 24 Genpact-style: a REQUIRED Workday skills search whose rows are variants (no bare "Python"), with decoys, and a required file box
        "wd_skills": "single('My Experience', (f) => { f.append(typeaheadField('Type to Add Skills', 'skills', true, ['Python (Programming Language)','Python Scripting','Certified Python Developer','Python Django','SQL Server','SQL (Programming Language)','Machine Learning','Machine Learning Operations (MLOps)','Deep Learning Algorithms','Java','Docker'], { multi: true, maxRows: 12 })); f.append(fileField('Upload a file (5MB max)', 'resume', true)); }, 'wd_skills');",
        "selfid": "single('Self Identify', (f) => { f.append(listboxField('Disability Status', 'disability', true, ['Yes, I have a disability','No, I do not have a disability','I do not want to answer'])); f.append(textField('Name', 'sig_name', true)); f.append(dateField('Date', 'sig_date', true)); }, 'selfid');",
        # only EYES can do this one: the label is drawn by CSS (not in the page text) and the only way on is an icon-only round arrow button
        "visual": ("app.append(el('h1', { text: 'Quick apply' })); const st = document.createElement('style');"
                   "st.textContent = '.lbl::before{content:\\'Full name *\\';display:block;font:bold 15px Arial;margin-bottom:4px}'; document.head.append(st);"
                   "const w = el('div', { class: 'lbl' }); const i = el('input', { type: 'text' }); i.addEventListener('input', () => FP.values.name = i.value); w.append(i); app.append(w);"
                   "const go = el('div', { role: 'button', tabindex: '0', html: '<svg width=\\'28\\' height=\\'28\\' viewBox=\\'0 0 24 24\\'><path d=\\'M4 11h12.2l-5.6-5.6L12 4l8 8-8 8-1.4-1.4 5.6-5.6H4z\\' fill=\\'#fff\\'/></svg>' });"
                   "go.style.cssText = 'background:#0a66c2;width:52px;height:52px;border-radius:26px;display:flex;align-items:center;justify-content:center;cursor:pointer;margin-top:18px';"
                   "go.addEventListener('click', async () => { if (!i.value.trim()) return; await postResult('visual'); app.innerHTML = '<h1>Application submitted</h1>'; }); app.append(go);"),
        "overlay": ("const ov = el('div', { id: 'cookie', role: 'dialog' , html: '<p>We use cookies.</p>' }); ov.style.cssText='position:fixed;inset:0;background:rgba(0,0,0,.4);z-index:5000;display:flex;align-items:flex-end;justify-content:center';"
                    "const bx = el('div'); bx.style.cssText='background:#fff;padding:20px;width:100%'; bx.append(el('p',{text:'We use cookies to improve your experience.'})); const ok = el('button',{type:'button',text:'Accept all cookies'}); ok.addEventListener('click',()=>ov.remove()); bx.append(ok); ov.append(bx); document.body.append(ov);"
                    "single('Form behind a cookie banner', (f) => { f.append(textField('Full name', 'name', true), listboxField('Country', 'country', true, COUNTRIES)); }, 'overlay');"),
        "naukri": ("single('Recruiter questions', (f) => { f.append(radioField('Are you comfortable working from the Pune office?', 'office', true, ['Yes','No']), textField('Current CTC (in LPA)', 'ctc', true, 'number'),"
                   "textField('Expected CTC (in LPA)', 'ectc', true, 'number'), selectField('Notice period', 'notice', true, NOTICE), textField('Total experience in years', 'exp', true, 'number'), areaField('Describe a Python project you built', 'project', true)); }, 'naukri');"),
        "captcha": "app.append(el('h1',{text:'Verify you are human'}), el('p',{text:'Checking your browser before accessing. Complete the security check to continue.'}), el('iframe',{src:'https://challenges.cloudflare.com/x', title:'Cloudflare security challenge'}));",
    }
    return base + pages.get(name, "app.textContent = 'unknown page';")


def shadow_page() -> bytes:
    return b"""<!doctype html><html><head><meta charset="utf-8"><title>Shadow form</title></head><body><h1>Shadow DOM form</h1><div id="host"></div>
<script>const root = document.getElementById('host').attachShadow({mode:'open'});
root.innerHTML = '<label>Full name <input name="n"></label><br><label>City <input name="c"></label><br><button id="go" type="button">Submit application</button>';
root.getElementById('go').onclick = async () => { await fetch('/submit?site=shadow', {method:'POST', body: JSON.stringify({name: root.querySelector('[name=n]').value, city: root.querySelector('[name=c]').value})}); document.body.innerHTML = '<h1>Application submitted</h1>'; };</script></body></html>"""


def iframe_pages(path: str) -> bytes:
    if path == "/g/iframe":
        return b'<!doctype html><html><head><title>Iframe form</title></head><body><h1>Application</h1><iframe src="/g/iframe_inner" style="width:700px;height:420px;border:1px solid #999"></iframe></body></html>'
    return b"""<!doctype html><html><head><meta charset="utf-8"><title>inner</title></head><body><h2>Your details</h2><label>Full name <input name="n"></label><br>
<label>Country <select name="c"><option value="">Select...</option><option>India</option><option>Germany</option></select></label><br><button id="go" type="button">Submit application</button>
<script>document.getElementById('go').onclick = async () => { await fetch('/submit?site=iframe', {method:'POST', body: JSON.stringify({name: document.querySelector('[name=n]').value, country: document.querySelector('[name=c]').value})}); document.body.innerHTML = '<h1>Application submitted</h1>'; };</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a) -> None:   # quiet
        pass

    def _send(self, body: bytes, ctype: str = "text/html; charset=utf-8", code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:   # noqa: N802
        u = urlparse(self.path)
        q = parse_qs(u.query)
        v = (q.get("v") or ["1"])[0]
        if u.path == "/wd":
            self._send(page(wd_js(v), "Careers - Application", {**q, "delay": q.get("delay") or ["2500"]}))
        elif u.path == "/g/shadow":
            self._send(shadow_page())
        elif u.path in ("/g/iframe", "/g/iframe_inner"):
            self._send(iframe_pages(u.path))
        elif u.path.startswith("/g/"):
            self._send(page(gallery_js(u.path[3:], v), "Form - " + u.path[3:], q))
        elif u.path.startswith("/lab/"):
            self._send(lab_page(u.path[5:]))
        elif u.path == "/__result":
            self._send(json.dumps(RESULTS.get((q.get("site") or [""])[0], {})).encode(), "application/json")
        elif u.path == "/__reset":
            RESULTS.clear()
            self._send(b"ok")
        else:
            self._send(b"not found", code=404)

    def do_POST(self) -> None:   # noqa: N802
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        try:
            RESULTS[(parse_qs(u.query).get("site") or ["x"])[0]] = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            pass
        self._send(b"{}", "application/json")


def lab_page(name: str) -> bytes:
    """FORM LAB page (tests/mock_portals/lab.js + lab_spec.py): every kind of control, built from the field list."""
    from . import lab_spec
    pages = lab_spec.pages(colleges("alias"))
    if name not in pages:
        return b"no such lab page"
    kit = (HERE / "lab.js").read_text(encoding="utf-8")
    spec = json.dumps({k: v for k, v in pages[name].items() if k not in ("extra_expect",)}, default=list)
    dep = lab_spec.DEP_JS.replace("%COUNTRIES%", json.dumps(list(lab_spec.DEP))).replace("%DEP%", json.dumps(lab_spec.DEP))
    html = f"""<!doctype html><html><head><meta charset="utf-8"><title>Careers - {pages[name]['title']}</title></head>
<body style="font-family:sans-serif;max-width:820px;margin:20px auto"><div id="app"><div role="progressbar" aria-busy="true">Loading...</div></div>
<script>{kit}
setTimeout(() => {{ try {{ buildPage({spec}); {dep} }} catch (e) {{ document.getElementById('app').textContent = 'JS error ' + e; }} }}, 400);
</script></body></html>"""
    return html.encode("utf-8")


def start(port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


if __name__ == "__main__":
    srv, base = start(int(sys.argv[1]) if len(sys.argv) > 1 else 8765)
    print("mock portals on", base, flush=True)
    threading.Event().wait()
