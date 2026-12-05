/* FORM LAB: every kind of form control a career site uses, built from a JSON field list (tests/mock_portals/lab_spec.py).
   Each control writes what it currently HOLDS into LAB.values[key] (what a real portal would receive); Submit validates required fields
   (errors appear only after Submit, like most portals) and POSTs LAB.values to /submit?site=<page>.
   Label styles (where the question text sits): for, wrap, aria, labelledby, placeholder, above, legend, table, nostar (required, no '*'). */
const LAB = { values: {}, req: {}, errs: {}, ctrls: {} };
window.LAB = LAB;   // a top-level const is not window.LAB: the iframe field writes through parent.LAB
const rid = () => 'l' + Math.random().toString(36).slice(2, 9);
const el = (tag, attrs = {}, kids = []) => { const e = document.createElement(tag); for (const [k, v] of Object.entries(attrs)) { if (v === undefined || v === null) continue;
  if (k === 'text') e.textContent = v; else if (k === 'html') e.innerHTML = v; else if (k === 'style') e.style.cssText = v; else e.setAttribute(k, v); }
  for (const c of [].concat(kids)) if (c !== null && c !== undefined) e.append(c); return e; };
const set = (k, v) => { LAB.values[k] = v; const er = LAB.errs[k]; if (er && v !== '' && v !== false && !(Array.isArray(v) && !v.length)) { er.textContent = ''; const c = LAB.ctrls[k]; if (c) c.removeAttribute('aria-invalid'); } };

let openPop = null;
function closePop() { if (openPop) { openPop.remove(); openPop = null; } document.querySelectorAll('[data-lab-open]').forEach(x => { x.setAttribute('aria-expanded', 'false'); x.removeAttribute('data-lab-open'); }); }
document.addEventListener('mousedown', ev => { if (openPop && !openPop.contains(ev.target) && !ev.target.closest('[data-lab-anchor]')) closePop(); });
function popup(anchor, rows, onPick, opts = {}) {   // a list drawn in a portal at the end of <body> (like React / Workday), optionally virtualized
  closePop();
  const ul = el('ul', { role: 'listbox', id: rid() });
  ul.style.cssText = 'position:absolute;z-index:1000;background:#fff;border:1px solid #777;margin:0;padding:0;list-style:none;max-height:' + (opts.h || 240) + 'px;overflow:auto;min-width:280px';
  const r = anchor.getBoundingClientRect(); ul.style.left = (r.left + scrollX) + 'px'; ul.style.top = (r.bottom + scrollY) + 'px';
  const ROW = 28;
  const paint = from => {
    ul.innerHTML = '';
    const slice = opts.virtual ? rows.slice(from, from + 9) : rows;
    if (!rows.length) ul.append(el('li', { role: 'option', 'aria-disabled': 'true', text: opts.empty || 'No results found' }));
    if (opts.virtual) { const t = el('li', { 'aria-hidden': 'true' }); t.style.height = from * ROW + 'px'; ul.append(t); }
    for (const row of slice) {
      const isGroup = typeof row === 'object' && row.group;
      const text = isGroup ? row.group : row;
      const li = el('li', { role: isGroup ? 'presentation' : 'option', text: isGroup ? text : text, 'aria-selected': 'false' });
      li.style.cssText = 'padding:0 10px;height:' + ROW + 'px;line-height:' + ROW + 'px;box-sizing:border-box;cursor:pointer;white-space:nowrap' + (isGroup ? ';font-weight:bold;color:#555' : '');
      if (!isGroup) li.addEventListener('click', () => { onPick(text); closePop(); });
      ul.append(li);
    }
    if (opts.virtual) { const b = el('li', { 'aria-hidden': 'true' }); b.style.height = Math.max(0, rows.length - from - 9) * ROW + 'px'; ul.append(b); }
  };
  paint(0);
  if (opts.virtual) ul.addEventListener('scroll', () => { const st = ul.scrollTop; paint(Math.floor(st / ROW)); ul.scrollTop = st; });
  document.body.append(ul); openPop = ul;
  anchor.setAttribute('aria-expanded', 'true'); anchor.setAttribute('data-lab-open', '1'); anchor.setAttribute('aria-controls', ul.id);
  return ul;
}

/* ---------------------------------------------------------------- label placement */
function place(f, control, opts = {}) {
  const id = control.id || (control.id = rid());
  const star = f.req && f.style !== 'nostar' ? ' *' : '';
  const text = f.label + star;
  const wrap = el('div', { class: 'field', 'data-key': f.key, style: 'margin:14px 0' });
  const err = el('div', { class: 'error', role: 'alert', style: 'color:#b00;font-size:13px' });
  LAB.errs[f.key] = err; LAB.ctrls[f.key] = opts.focus || control;
  if (f.req) { LAB.req[f.key] = true; if (f.style === 'nostar') (opts.focus || control).setAttribute('aria-required', 'true'); }
  const target = opts.focus || control;
  const st = f.style || 'for';
  if (st === 'for' || st === 'nostar') { if (opts.group) wrap.append(el('div', { id: id + '_q', text }), control), control.setAttribute('aria-labelledby', id + '_q'); else wrap.append(el('label', { for: target.id || (target.id = rid()), text, style: 'display:block' }), control); }
  else if (st === 'wrap') { const l = el('label', { style: 'display:block' }); l.append(text + ' ', control); wrap.append(l); }
  else if (st === 'aria') { target.setAttribute('aria-label', text); wrap.append(control); }
  else if (st === 'labelledby') { const h = el('h4', { id: rid(), text, style: 'margin:0' }); target.setAttribute('aria-labelledby', h.id); wrap.append(h, control); }
  else if (st === 'placeholder') { target.setAttribute('placeholder', text); wrap.append(control); }
  else if (st === 'above') { wrap.append(el('div', { class: 'q', text, style: 'font-weight:600' }), el('div', {}, [el('div', {}, [control])])); }
  else if (st === 'legend') { const fs = el('fieldset', { style: 'border:1px solid #ccc' }); fs.append(el('legend', { text }), control); wrap.append(fs); }
  else if (st === 'table') { const t = el('table'); const tr = el('tr'); tr.append(el('td', { text, style: 'width:220px' }), el('td', {}, [control])); t.append(tr); wrap.append(t); }
  else if (st === 'none') { wrap.append(control); }
  if (f.help) wrap.append(el('div', { text: f.help, style: 'font-size:12px;color:#666' }));
  wrap.append(err);
  return wrap;
}

/* ---------------------------------------------------------------- widgets */
const W = {};
W.text = f => { const i = el('input', { type: f.type || 'text', id: rid(), name: f.name || rid(), maxlength: f.max });
  i.addEventListener('input', () => { let v = i.value; if (f.intOnly) { v = v.replace(/[^\d]/g, ''); i.value = v; } set(f.key, v); });
  if (f.broken) i.addEventListener('blur', () => { LAB.errs[f.key].textContent = 'This code is not valid'; i.setAttribute('aria-invalid', 'true'); LAB.values[f.key] = ''; });
  set(f.key, ''); return place(f, i); };
W.textarea = f => { const t = el('textarea', { id: rid(), rows: 4, cols: 60, maxlength: f.max }); t.addEventListener('input', () => set(f.key, t.value)); set(f.key, ''); return place(f, t); };
W.ce = f => { const d = el('div', { contenteditable: 'true', role: 'textbox', 'aria-multiline': 'true', id: rid(), style: 'border:1px solid #999;min-height:60px;padding:4px' });
  d.addEventListener('input', () => set(f.key, d.innerText.trim())); set(f.key, ''); return place(f, d); };
W.select = f => { const s = el('select', { id: rid(), name: f.name || rid() });
  const fill = () => { s.innerHTML = ''; s.append(el('option', { value: '', text: f.placeholder || 'Select...' }));
    if (f.groups) for (const [g, opts] of Object.entries(f.groups)) { const og = el('optgroup', { label: g }); opts.forEach(o => og.append(el('option', { value: o, text: o }))); s.append(og); }
    else (f.options || []).forEach(o => s.append(el('option', { value: o, text: o }))); };
  if (f.lateMs) { s.append(el('option', { value: '', text: 'Loading...' })); setTimeout(fill, f.lateMs); } else fill();
  s.addEventListener('change', () => set(f.key, s.value)); set(f.key, ''); return place(f, s); };
W.listbox = f => { const b = el('button', { type: 'button', id: rid(), 'aria-haspopup': 'listbox', 'aria-expanded': 'false', 'data-lab-anchor': '1', text: f.placeholder || 'Select One' });
  b.addEventListener('click', () => { if (openPop) { closePop(); return; } popup(b, f.options, t => { b.textContent = t; set(f.key, t); }, { virtual: f.virtual, h: f.h }); });
  set(f.key, ''); return place(f, b); };
W.popsearch = f => {   // a button that opens a popup with its OWN search box (country-code pickers)
  const b = el('button', { type: 'button', id: rid(), 'aria-haspopup': 'dialog', 'data-lab-anchor': '1', text: f.placeholder || 'Choose' });
  b.addEventListener('click', () => {
    if (openPop) { closePop(); return; }
    closePop();
    const box = el('div', { role: 'dialog', 'aria-label': f.label + ' search', style: 'position:absolute;z-index:1000;background:#fff;border:1px solid #777;padding:6px' });
    const r = b.getBoundingClientRect(); box.style.left = (r.left + scrollX) + 'px'; box.style.top = (r.bottom + scrollY) + 'px';
    const q = el('input', { type: 'search', placeholder: 'Search', 'aria-label': 'Search ' + f.label });
    const ul = el('ul', { role: 'listbox', style: 'list-style:none;margin:0;padding:0;max-height:200px;overflow:auto' });
    const draw = () => { ul.innerHTML = ''; f.options.filter(o => o.toLowerCase().includes(q.value.toLowerCase())).slice(0, 40).forEach(o => {
      const li = el('li', { role: 'option', text: o, style: 'padding:3px 6px;cursor:pointer' }); li.addEventListener('click', () => { b.textContent = o; set(f.key, o); closePop(); }); ul.append(li); }); };
    q.addEventListener('input', draw); draw(); box.append(q, ul); document.body.append(box); openPop = box; b.setAttribute('data-lab-open', '1'); b.setAttribute('aria-expanded', 'true'); q.focus();
  });
  set(f.key, ''); return place(f, b); };
W.combo = f => {   // type-ahead input. modes: filter (as you type), min (needs f.min letters), async (rows after a delay), enter (search only on Enter)
  // pick: value set ONLY by choosing a row (typed text alone = empty);  free: typed text is the value unless a row is chosen
  const i = el('input', { type: 'text', id: rid(), role: 'combobox', 'aria-autocomplete': 'list', 'aria-expanded': 'false', autocomplete: 'off', 'data-lab-anchor': '1' });
  if (f.pick) { const hint = el('span', { text: 'Choose from list', style: 'color:#888;margin-left:6px' }); var extra = hint; }
  let timer = null;
  const run = () => { const q = i.value.trim().toLowerCase();
    if (f.mode === 'min' && q.length < (f.min || 2)) { closePop(); return; }
    if (!q && f.mode !== 'open') { closePop(); return; }
    const rows = f.options.filter(o => o.toLowerCase().includes(q)).slice(0, f.maxRows || 30);
    popup(i, rows, t => { i.value = t; set(f.key, t); }, { virtual: f.virtual }); };
  i.addEventListener('input', () => { if (f.pick) set(f.key, ''); else set(f.key, i.value);
    if (f.mode === 'enter') return; clearTimeout(timer); timer = setTimeout(run, f.mode === 'async' ? 900 : 150); });
  i.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); run(); } if (e.key === 'ArrowDown' && f.mode === 'open') run(); });
  if (f.mode === 'open') i.addEventListener('focus', run);
  set(f.key, '');
  const holder = el('span', {}, [i]); if (extra) holder.append(extra);
  return place(f, holder, { focus: i }); };
W.tree = f => {   // one popup, two levels: click a category, then its sub-row (nested dropdown)
  const b = el('button', { type: 'button', id: rid(), 'aria-haspopup': 'tree', 'data-lab-anchor': '1', text: 'Select' });
  b.addEventListener('click', () => {
    if (openPop) { closePop(); return; }
    const showCats = () => popup(b, Object.keys(f.tree).map(c => c + ' ›'), c => setTimeout(() => showSubs(c.replace(/ ›$/, '')), 0));
    const showSubs = c => { const ul = popup(b, ['‹ Back'].concat(f.tree[c]), s => { if (s === '‹ Back') setTimeout(showCats, 0); else { b.textContent = c + ' / ' + s; set(f.key, s); } }); };
    showCats(); });
  set(f.key, ''); return place(f, b); };
W.radio = f => { const g = el('div', { id: rid() }); const nm = rid();
  f.options.forEach(o => { const r = el('input', { type: 'radio', name: nm, value: o, id: f.siblingLabels ? undefined : rid() });
    r.addEventListener('change', () => set(f.key, o));
    if (f.siblingLabels) g.append(el('span', { style: 'margin-right:12px' }, [r, el('span', { text: ' ' + o })]));
    else g.append(r, el('label', { for: r.id, text: o, style: 'margin-right:12px' })); });
  g.setAttribute('role', 'radiogroup'); set(f.key, ''); return place(f, g, { group: true }); };
W.ariaradio = f => { const g = el('div', { role: 'radiogroup', id: rid() });
  f.options.forEach(o => { const r = el('div', { role: 'radio', 'aria-checked': 'false', tabindex: '0', text: o, style: 'display:inline-block;border:1px solid #999;padding:4px 10px;margin-right:6px;cursor:pointer' });
    const pickIt = () => { g.querySelectorAll('[role=radio]').forEach(x => x.setAttribute('aria-checked', 'false')); r.setAttribute('aria-checked', 'true'); set(f.key, o); };
    r.addEventListener('click', pickIt); r.addEventListener('keydown', e => { if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); pickIt(); } }); g.append(r); });
  set(f.key, ''); return place(f, g, { group: true }); };
W.pills = f => { const g = el('div', { role: 'group', id: rid() });
  f.options.forEach(o => { const b = el('button', { type: 'button', 'aria-pressed': 'false', text: o, style: 'margin-right:6px' });
    b.addEventListener('click', () => { g.querySelectorAll('button').forEach(x => x.setAttribute('aria-pressed', 'false')); b.setAttribute('aria-pressed', 'true'); set(f.key, o); }); g.append(b); });
  set(f.key, ''); return place(f, g, { group: true }); };
W.check = f => { const c = el('input', { type: 'checkbox', id: rid() }); c.addEventListener('change', () => set(f.key, c.checked)); set(f.key, false);
  if ((f.style || 'for') === 'for') { const w = el('div', { class: 'field', style: 'margin:14px 0' }); const err = el('div', { role: 'alert', style: 'color:#b00' }); LAB.errs[f.key] = err; LAB.ctrls[f.key] = c; if (f.req) LAB.req[f.key] = true;
    const l = el('label', { for: c.id }); l.innerHTML = f.label + (f.link ? ' <a href="#" onclick="return false">' + f.link + '</a>' : '') + (f.req ? ' *' : ''); w.append(c, l, err); return w; }
  return place(f, c); };
W.ariacheck = f => { const c = el('div', { role: 'checkbox', 'aria-checked': 'false', tabindex: '0', id: rid(), style: 'display:inline-block;width:16px;height:16px;border:1px solid #333;cursor:pointer' });
  const flip = () => { const on = c.getAttribute('aria-checked') !== 'true'; c.setAttribute('aria-checked', String(on)); c.textContent = on ? '✓' : ''; set(f.key, on); };
  c.addEventListener('click', flip); c.addEventListener('keydown', e => { if (e.key === ' ') { e.preventDefault(); flip(); } }); set(f.key, false); return place(f, c); };
W.checkgroup = f => { const g = el('div', { role: 'group', id: rid() }); const vals = [];
  f.options.forEach(o => { const c = el('input', { type: 'checkbox', id: rid(), value: o }); c.addEventListener('change', () => { const k = vals.indexOf(o); if (c.checked && k < 0) vals.push(o); if (!c.checked && k >= 0) vals.splice(k, 1); set(f.key, vals.slice()); });
    g.append(el('span', { style: 'margin-right:10px' }, [c, el('label', { for: c.id, text: ' ' + o })])); });
  set(f.key, []); return place(f, g, { group: true }); };
W.switch = f => { const s = el('button', { type: 'button', role: 'switch', 'aria-checked': 'false', id: rid(), text: 'Off' });
  s.addEventListener('click', () => { const on = s.getAttribute('aria-checked') !== 'true'; s.setAttribute('aria-checked', String(on)); s.textContent = on ? 'On' : 'Off'; set(f.key, on); }); set(f.key, false); return place(f, s); };
W.slider = f => { const r = el('input', { type: 'range', min: f.min || 1, max: f.max || 10, step: 1, value: f.start || 1, id: rid() }); const out = el('output', { text: r.value });
  r.addEventListener('input', () => { out.textContent = r.value; set(f.key, r.value); }); set(f.key, ''); const h = el('span', {}, [r, out]); return place(f, h, { focus: r }); };
W.date = f => { const d = el('input', { type: f.type || 'date', id: rid(), min: f.min === 'today' ? new Date().toISOString().slice(0, 10) : f.min });
  d.addEventListener('input', () => set(f.key, d.value)); d.addEventListener('change', () => set(f.key, d.value)); set(f.key, ''); return place(f, d); };
W.datemask = f => { const i = el('input', { type: 'text', id: rid(), inputmode: 'numeric', maxlength: 10 });
  if (f.style !== 'placeholder') i.setAttribute('placeholder', 'DD/MM/YYYY');
  i.addEventListener('input', () => { let v = i.value.replace(/\D/g, '').slice(0, 8); if (v.length > 4) v = v.slice(0, 2) + '/' + v.slice(2, 4) + '/' + v.slice(4); else if (v.length > 2) v = v.slice(0, 2) + '/' + v.slice(2); i.value = v; set(f.key, v.length === 10 ? v : ''); });
  set(f.key, ''); return place(f, i); };
W.dateselects = f => { const box = el('div', { role: 'group', id: rid() }); const parts = { d: '', m: '', y: '' };
  const mk = (lab, opts) => { const s = el('select', { 'aria-label': lab }); s.append(el('option', { value: '', text: lab })); opts.forEach(o => s.append(el('option', { value: o, text: o }))); return s; };
  const months = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
  const sd = mk('Day', Array.from({ length: 31 }, (_, i) => String(i + 1))), sm = mk('Month', months), sy = mk('Year', Array.from({ length: 60 }, (_, i) => String(2030 - i)));
  const upd = () => { parts.d = sd.value; parts.m = sm.value; parts.y = sy.value; set(f.key, parts.d && parts.m && parts.y ? parts.y + '-' + String(months.indexOf(parts.m) + 1).padStart(2, '0') + '-' + parts.d.padStart(2, '0') : ''); };
  [sd, sm, sy].forEach(s => s.addEventListener('change', upd)); box.append(sd, sm, sy); set(f.key, ''); return place(f, box, { group: true }); };
W.datespin = f => { const w = el('div', { role: 'group', id: rid() });
  const m = el('input', { role: 'spinbutton', 'aria-label': 'Month', placeholder: 'MM', size: 2 }), y = el('input', { role: 'spinbutton', 'aria-label': 'Year', placeholder: 'YYYY', size: 4 });
  const upd = () => set(f.key, m.value && y.value.length === 4 ? m.value.padStart(2, '0') + '/' + y.value : '');
  m.addEventListener('input', () => { m.value = m.value.replace(/\D/g, '').slice(0, 2); if (m.value.length === 2) y.focus(); upd(); });
  y.addEventListener('input', () => { y.value = y.value.replace(/\D/g, '').slice(0, 4); upd(); });
  w.append(m, ' / ', y); set(f.key, ''); return place(f, w, { group: true }); };
W.calendar = f => {   // a read-only box; a calendar grid opens on click (month arrows, day buttons); days before today are disabled
  const i = el('input', { type: 'text', readonly: 'readonly', id: rid(), placeholder: 'Pick a date', 'data-lab-anchor': '1', 'aria-haspopup': 'dialog' });
  let view = new Date(); view.setDate(1);
  const draw = () => { closePop(); const box = el('div', { role: 'dialog', 'aria-label': 'Choose date', style: 'position:absolute;z-index:1000;background:#fff;border:1px solid #777;padding:6px' });
    const r = i.getBoundingClientRect(); box.style.left = (r.left + scrollX) + 'px'; box.style.top = (r.bottom + scrollY) + 'px';
    const head = el('div', {}); const prev = el('button', { type: 'button', 'aria-label': 'Previous month', text: '‹' }), next = el('button', { type: 'button', 'aria-label': 'Next month', text: '›' });
    head.append(prev, el('span', { text: ' ' + view.toLocaleString('en-US', { month: 'long', year: 'numeric' }) + ' ', 'aria-live': 'polite' }), next);
    prev.addEventListener('click', () => { view.setMonth(view.getMonth() - 1); draw(); }); next.addEventListener('click', () => { view.setMonth(view.getMonth() + 1); draw(); });
    const grid = el('div', { role: 'grid' }); const today = new Date(); today.setHours(0, 0, 0, 0);
    const days = new Date(view.getFullYear(), view.getMonth() + 1, 0).getDate();
    for (let d = 1; d <= days; d++) { const dt = new Date(view.getFullYear(), view.getMonth(), d); const b = el('button', { type: 'button', role: 'gridcell', text: String(d), 'aria-label': dt.toDateString() });
      if (dt < today) b.setAttribute('disabled', 'disabled');
      b.addEventListener('click', () => { const iso = dt.getFullYear() + '-' + String(dt.getMonth() + 1).padStart(2, '0') + '-' + String(d).padStart(2, '0'); i.value = String(d).padStart(2, '0') + '/' + String(dt.getMonth() + 1).padStart(2, '0') + '/' + dt.getFullYear(); set(f.key, iso); closePop(); });
      grid.append(b); }
    box.append(head, grid); document.body.append(box); openPop = box; i.setAttribute('data-lab-open', '1'); };
  i.addEventListener('click', draw); set(f.key, ''); return place(f, i); };
W.file = f => { const inp = el('input', { type: 'file', id: rid(), accept: '.pdf,.doc,.docx' });
  inp.addEventListener('change', () => set(f.key, inp.files.length ? inp.files[0].name : ''));
  set(f.key, '');
  if (f.variant === 'button') { inp.style.display = 'none'; const b = el('button', { type: 'button', text: f.button || 'Upload resume' }); b.addEventListener('click', () => inp.click());
    const shown = el('span', { style: 'margin-left:8px' }); inp.addEventListener('change', () => shown.textContent = inp.files.length ? inp.files[0].name : ''); return place(f, el('div', {}, [inp, b, shown]), { focus: b }); }
  if (f.variant === 'drop') { inp.style.cssText = 'position:absolute;left:-9999px'; const z = el('div', { style: 'border:2px dashed #999;padding:20px;text-align:center' });
    const a = el('a', { href: '#', text: 'browse' }); a.addEventListener('click', e => { e.preventDefault(); inp.click(); });
    z.append('Drag and drop your CV here or ', a); const shown = el('div'); inp.addEventListener('change', () => shown.textContent = inp.files.length ? 'Attached: ' + inp.files[0].name : ''); z.append(shown, inp); return place(f, z, { focus: a }); }
  return place(f, inp); };
W.chips = f => { const box = el('div', { 'data-automation-id': 'multiSelectContainer' }); const chips = el('div'); const vals = [];
  const i = el('input', { type: 'text', role: 'combobox', id: rid(), placeholder: 'Search', 'aria-expanded': 'false', autocomplete: 'off', 'data-lab-anchor': '1' });
  const run = () => { const q = i.value.trim().toLowerCase(); if (!q) return; popup(i, f.options.filter(o => o.toLowerCase().includes(q)).slice(0, 25), t => {
    if (!vals.includes(t)) vals.push(t); chips.innerHTML = ''; vals.forEach(v => chips.append(el('div', { 'data-automation-id': 'selectedItem', class: 'chip', text: v, style: 'display:inline-block;background:#def;margin:2px;padding:2px 6px' }))); i.value = ''; set(f.key, vals.slice()); }); };
  i.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); run(); } });
  box.append(chips, i); set(f.key, []); return place(f, box, { focus: i }); };
W.phonecc = f => { const s = el('select', { 'aria-label': 'Country code' }); f.codes.forEach(c => s.append(el('option', { value: c, text: c }))); s.value = f.codes[0];
  const i = el('input', { type: 'tel', id: rid() }); const upd = () => set(f.key, i.value.trim() ? s.value + ' ' + i.value.trim() : '');
  s.addEventListener('change', upd); i.addEventListener('input', upd); set(f.key, ''); return place(f, el('span', {}, [s, ' ', i]), { focus: i }); };
W.salary = f => { const cur = el('select', { 'aria-label': 'Currency' }); ['USD', 'EUR', 'INR', 'GBP'].forEach(c => cur.append(el('option', { value: c, text: c })));
  const amt = el('input', { type: 'number', id: rid(), min: 0 }); const per = el('select', { 'aria-label': 'Period' }); ['per month', 'per annum'].forEach(c => per.append(el('option', { value: c, text: c })));
  const upd = () => set(f.key, amt.value ? amt.value + ' ' + cur.value + ' ' + per.value : ''); [cur, amt, per].forEach(x => x.addEventListener('input', upd)); [cur, per].forEach(x => x.addEventListener('change', upd));
  set(f.key, ''); return place(f, el('span', {}, [cur, ' ', amt, ' ', per]), { focus: amt }); };
W.shadow = f => { const host = el('div'); const root = host.attachShadow({ mode: 'open' });
  const l = el('label', { text: f.label + (f.req ? ' *' : '') }); const i = el('input', { type: 'text', id: 'sh' + rid() }); l.setAttribute('for', i.id);
  i.addEventListener('input', () => set(f.key, i.value)); root.append(l, i); set(f.key, ''); if (f.req) LAB.req[f.key] = true;
  const w = el('div', { class: 'field', style: 'margin:14px 0' }); const err = el('div', { role: 'alert', style: 'color:#b00' }); LAB.errs[f.key] = err; w.append(host, err); return w; };
W.iframe = f => { const fr = el('iframe', { title: f.label, style: 'width:100%;height:70px;border:1px solid #ccc' });
  fr.srcdoc = '<label for="x">' + f.label + (f.req ? ' *' : '') + '</label> <input id="x" type="text" oninput="parent.LAB.values[\'' + f.key + '\']=this.value">';
  set(f.key, ''); if (f.req) LAB.req[f.key] = true; const w = el('div', { class: 'field', style: 'margin:14px 0' }); const err = el('div', { role: 'alert', style: 'color:#b00' }); LAB.errs[f.key] = err; w.append(fr, err); return w; };
W.repeat = f => {   // education blocks: block 1 exists; "Add another education" adds more (each block: school, degree, from/to year)
  const box = el('div', { id: rid() }); let n = 0;
  const add = () => { const k = n++; const blk = el('div', { class: 'block', style: 'border:1px solid #ccc;padding:6px;margin:6px 0' });
    blk.append(el('h4', { text: 'Education ' + (k + 1) }));
    for (const [sub, lab] of [['school', 'School or University'], ['degree', 'Degree'], ['from', 'From year'], ['to', 'To year']]) {
      const i = el('input', { type: 'text', id: rid() }); const key = f.key + '_' + k + '_' + sub; i.addEventListener('input', () => set(key, i.value)); set(key, '');
      blk.append(el('label', { for: i.id, text: lab + (k === 0 && sub !== 'to' ? ' *' : ''), style: 'display:block' }), i); if (k === 0 && sub !== 'to') LAB.req[key] = true; }
    box.insertBefore(blk, addBtn); set(f.key + '_count', n); };
  const addBtn = el('button', { type: 'button', text: 'Add another education' }); addBtn.addEventListener('click', add);
  box.append(addBtn); add(); return el('div', { class: 'field' }, [el('h3', { text: f.label }), box]); };
W.html = f => el('div', { html: f.html });

/* ---------------------------------------------------------------- batch 2 */
W.conditional = f => {   // a Yes/No question; the follow-up field exists only after the right answer (required when shown)
  const box = el('div', { id: rid() }); const g = el('div', { role: 'radiogroup', id: rid() }); const nm = rid(); let follow = null;
  ['Yes', 'No'].forEach(o => { const r = el('input', { type: 'radio', name: nm, value: o, id: rid() });
    r.addEventListener('change', () => { set(f.key, o);
      if (follow) { follow.remove(); follow = null; delete LAB.req[f.key + '_more']; set(f.key + '_more', ''); }
      if (o === f.reveal_on) { const inp = el('input', { type: 'text', id: rid() }); inp.addEventListener('input', () => set(f.key + '_more', inp.value));
        follow = el('div', { class: 'field', style: 'margin:8px 0 0 20px' }, [el('label', { for: inp.id, text: f.more_label + ' *', style: 'display:block' }), inp]);
        LAB.req[f.key + '_more'] = true; box.append(follow); } });
    g.append(r, el('label', { for: r.id, text: o, style: 'margin-right:12px' })); });
  set(f.key, ''); set(f.key + '_more', ''); box.append(g); return place(f, box, { group: true }); };
W.multiselect = f => { const s = el('select', { id: rid(), multiple: 'multiple', size: 6 }); f.options.forEach(o => s.append(el('option', { value: o, text: o })));
  s.addEventListener('change', () => set(f.key, [...s.selectedOptions].map(o => o.value))); set(f.key, []); return place(f, s); };
W.stars = f => { const g = el('div', { role: 'radiogroup', id: rid() });
  for (let k = 1; k <= 5; k++) { const b = el('button', { type: 'button', role: 'radio', 'aria-checked': 'false', 'aria-label': k + (k === 1 ? ' star' : ' stars'), text: '☆', style: 'font-size:20px;border:none;background:none;cursor:pointer' });
    b.addEventListener('click', () => { g.querySelectorAll('button').forEach((x, i) => { x.textContent = i < k ? '★' : '☆'; x.setAttribute('aria-checked', String(i + 1 === k)); }); set(f.key, String(k)); }); g.append(b); }
  set(f.key, ''); return place(f, g, { group: true }); };
W.stepper = f => { const i = el('input', { type: 'text', role: 'spinbutton', id: rid(), value: String(f.start ?? 3), 'aria-valuemin': '0', 'aria-valuemax': '24', readonly: 'readonly', size: 3 });
  const minus = el('button', { type: 'button', 'aria-label': 'Decrease', text: '−' }), plus = el('button', { type: 'button', 'aria-label': 'Increase', text: '+' });
  const upd = d => { const v = Math.max(0, Math.min(24, (+i.value || 0) + d)); i.value = String(v); i.setAttribute('aria-valuenow', i.value); set(f.key, i.value); };
  minus.addEventListener('click', () => upd(-1)); plus.addEventListener('click', () => upd(1)); i.setAttribute('aria-valuenow', i.value); set(f.key, i.value);
  return place(f, el('span', {}, [minus, ' ', i, ' ', plus]), { focus: i }); };
W.time = f => { const t = el('input', { type: 'time', id: rid() }); t.addEventListener('input', () => set(f.key, t.value)); t.addEventListener('change', () => set(f.key, t.value)); set(f.key, ''); return place(f, t); };
W.select2 = f => {   // jQuery Select2: the real <select> is hidden; a span shows the choice and opens a search box + list
  const s = el('select', { id: rid(), 'aria-hidden': 'true', tabindex: '-1', style: 'display:none' }); s.append(el('option', { value: '', text: '' })); f.options.forEach(o => s.append(el('option', { value: o, text: o })));
  const shown = el('span', { class: 'select2-selection', role: 'combobox', 'aria-haspopup': 'true', 'aria-expanded': 'false', tabindex: '0', 'data-lab-anchor': '1', id: rid(),
    style: 'display:inline-block;min-width:240px;border:1px solid #aaa;padding:4px;cursor:pointer' }, [el('span', { class: 'select2-selection__rendered', text: 'Select an option' })]);
  shown.addEventListener('click', () => { if (openPop) { closePop(); return; }
    const box = el('span', { class: 'select2-dropdown', style: 'position:absolute;z-index:1000;background:#fff;border:1px solid #aaa;padding:4px' });
    const r = shown.getBoundingClientRect(); box.style.left = (r.left + scrollX) + 'px'; box.style.top = (r.bottom + scrollY) + 'px';
    const q = el('input', { class: 'select2-search__field', type: 'search', role: 'searchbox', 'aria-autocomplete': 'list' });
    const ul = el('ul', { role: 'listbox', class: 'select2-results__options', style: 'list-style:none;margin:0;padding:0;max-height:200px;overflow:auto' });
    const draw = () => { ul.innerHTML = ''; f.options.filter(o => o.toLowerCase().includes(q.value.toLowerCase())).slice(0, 50).forEach(o => {
      const li = el('li', { role: 'option', class: 'select2-results__option', text: o, style: 'padding:2px 6px;cursor:pointer' });
      li.addEventListener('mouseup', () => { s.value = o; shown.firstChild.textContent = o; set(f.key, o); closePop(); }); ul.append(li); }); };
    q.addEventListener('input', draw); draw(); box.append(q, ul); document.body.append(box); openPop = box; shown.setAttribute('aria-expanded', 'true'); shown.setAttribute('data-lab-open', '1'); q.focus(); });
  set(f.key, ''); return place(f, el('span', {}, [s, shown]), { focus: shown }); };
W.muiselect = f => {   // Material UI Select: a div[role=button] showing the value, the list in a portal, selection on click
  const d = el('div', { role: 'button', tabindex: '0', 'aria-haspopup': 'listbox', id: rid(), 'data-lab-anchor': '1', style: 'display:inline-block;min-width:240px;border-bottom:1px solid #333;padding:6px;cursor:pointer' }, [el('span', { html: '&#8203;' })]);
  const hidden = el('input', { type: 'hidden', name: f.key });
  d.addEventListener('click', () => { if (openPop) { closePop(); return; } popup(d, f.options, t => { d.textContent = t; hidden.value = t; set(f.key, t); }); });
  d.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ' || e.key === 'ArrowDown') { e.preventDefault(); d.click(); } });
  set(f.key, ''); return place(f, el('span', {}, [d, hidden]), { focus: d }); };
W.atleast = f => {   // a checkbox group with a minimum: "select at least N"
  const g = el('div', { role: 'group', id: rid() }); const vals = [];
  f.options.forEach(o => { const c = el('input', { type: 'checkbox', id: rid() }); c.addEventListener('change', () => { const k = vals.indexOf(o); if (c.checked && k < 0) vals.push(o); if (!c.checked && k >= 0) vals.splice(k, 1); set(f.key, vals.length >= f.min ? vals.slice() : []); });
    g.append(el('span', { style: 'margin-right:10px' }, [c, el('label', { for: c.id, text: ' ' + o })])); });
  set(f.key, []); return place(f, g, { group: true }); };
W.password = f => {   // account creation: password + confirm (rules shown), value kept only when both match the rules
  const a = el('input', { type: 'password', id: rid(), autocomplete: 'new-password' }), b = el('input', { type: 'password', id: rid(), autocomplete: 'new-password' });
  const rules = el('div', { text: 'At least 8 characters, one upper-case letter, one number, one symbol.', style: 'font-size:12px;color:#666' });
  const upd = () => { const ok = a.value.length >= 8 && /[A-Z]/.test(a.value) && /\d/.test(a.value) && /[^A-Za-z0-9]/.test(a.value) && a.value === b.value; set(f.key, ok ? 'set' : ''); };
  a.addEventListener('input', upd); b.addEventListener('input', upd); set(f.key, '');
  const w = el('div', {}, [el('label', { for: a.id, text: 'Create password *', style: 'display:block' }), a, rules, el('label', { for: b.id, text: 'Confirm password *', style: 'display:block' }), b]);
  return place({ ...f, style: 'none' }, w, { focus: a }); };
W.richiframe = f => {   // TinyMCE / CKEditor style: the text area is an iframe whose body is contenteditable
  const fr = el('iframe', { title: f.label + ' editor', style: 'width:100%;height:110px;border:1px solid #999' });
  fr.addEventListener('load', () => { const doc = fr.contentDocument; doc.body.contentEditable = 'true'; doc.body.setAttribute('role', 'textbox'); doc.body.setAttribute('aria-label', f.label);
    doc.body.setAttribute('aria-multiline', 'true'); doc.body.style.fontFamily = 'sans-serif'; doc.body.addEventListener('input', () => set(f.key, doc.body.innerText.trim())); });
  fr.srcdoc = '<!doctype html><html><body></body></html>'; set(f.key, '');
  return place({ ...f, style: 'above' }, el('div', {}, [el('div', { text: 'B  I  U  •  link', style: 'background:#eee;font-size:12px;padding:2px' }), fr])); };
W.signature = f => {   // a drawing pad with a "type your name instead" switch
  const cv = el('canvas', { width: 360, height: 90, 'aria-label': 'Signature pad', style: 'border:1px solid #333;display:block' });
  const sw = el('button', { type: 'button', text: 'Type your signature instead' }); const box = el('div', {}, [cv, sw]);
  sw.addEventListener('click', () => { const i = el('input', { type: 'text', id: rid() }); i.addEventListener('input', () => set(f.key, i.value)); sw.replaceWith(el('div', {}, [el('label', { for: i.id, text: 'Type your full name as signature *' }), i])); });
  let drawn = false; cv.addEventListener('mousedown', () => { drawn = true; set(f.key, '(drawn)'); });
  set(f.key, ''); return place(f, box, { group: true }); };
W.decoy = f => { const b = el('button', { type: 'button', text: f.label, style: 'background:#0a66c2;color:#fff;border:none;padding:8px 14px' }); b.addEventListener('click', () => set(f.key, true)); set(f.key, false); return el('div', { class: 'field', style: 'margin:10px 0' }, [b]); };
W.captcha = f => { const c = el('div', { class: 'g-recaptcha', style: 'border:1px solid #ccc;padding:10px;width:280px', title: 'reCAPTCHA' });
  const box = el('div', { role: 'checkbox', 'aria-checked': 'false', tabindex: '0', 'aria-labelledby': 'rc_lbl', style: 'display:inline-block;width:22px;height:22px;border:2px solid #555' });
  box.addEventListener('click', () => { set(f.key, true); box.setAttribute('aria-checked', 'true'); box.textContent = '✓'; });
  c.append(box, el('span', { id: 'rc_lbl', text: " I'm not a robot" }), el('div', { text: 'reCAPTCHA · Privacy - Terms', style: 'font-size:10px;color:#777' }));
  LAB.req[f.key] = true; set(f.key, false); const w = el('div', { class: 'field' }, [c]); LAB.errs[f.key] = el('div'); return w; };
W.cookie = f => { const bar = el('div', { role: 'dialog', 'aria-label': 'Cookie consent', style: 'position:fixed;left:0;right:0;bottom:0;background:#222;color:#fff;padding:18px;z-index:60' });
  const acc = el('button', { type: 'button', text: 'Accept all cookies' }); acc.addEventListener('click', () => { bar.remove(); set(f.key, true); });
  bar.append('We use cookies to improve your experience. ', acc, ' ', el('button', { type: 'button', text: 'Cookie settings' })); setTimeout(() => document.body.append(bar), 300); set(f.key, false); return el('span'); };
W.stickyfooter = f => { const foot = el('div', { style: 'position:fixed;left:0;right:0;bottom:0;height:70px;background:rgba(240,240,240,.97);border-top:1px solid #aaa;z-index:30', text: 'Need help? Chat with us' });
  setTimeout(() => document.body.append(foot), 300); const pad = el('div', { style: 'height:400px' }, ['(more information about the role)']); return pad; };

/* ---------------------------------------------------------------- page */
function buildWizard(P) {   // several steps on one URL: Next validates the step, Back goes back (recorded: an applicant has no reason to go back)
  const app = document.getElementById('app'); let n = 0;
  const show = () => {
    app.innerHTML = ''; LAB.req = {}; LAB.errs = {}; LAB.ctrls = {};
    app.append(el('h1', { text: P.title }), el('p', { text: 'Step ' + (n + 1) + ' of ' + P.steps.length + ': ' + P.steps[n].name }), el('div', { id: 'errors', role: 'alert', style: 'color:#b00' }));
    const keep = JSON.parse(JSON.stringify(LAB.values));
    for (const f of P.steps[n].fields) app.append(W[f.kind](f));
    for (const [k, v] of Object.entries(keep)) if (!(k in LAB.values) || LAB.values[k] === '' || (Array.isArray(LAB.values[k]) && !LAB.values[k].length)) LAB.values[k] = v;
    const nav = el('div', { style: 'margin-top:16px' });
    if (n > 0) { const back = el('button', { type: 'button', text: 'Back' }); back.addEventListener('click', () => { LAB.values.__back = (LAB.values.__back || 0) + 1; n--; show(); }); nav.append(back, ' '); }
    const last = n === P.steps.length - 1;
    const next = el('button', { type: 'button', text: last ? 'Submit application' : 'Next' });
    next.addEventListener('click', async () => {
      let bad = 0;
      for (const k of Object.keys(LAB.req)) { const v = LAB.values[k]; if (v === undefined || v === '' || v === false || (Array.isArray(v) && !v.length)) { bad++; if (LAB.errs[k]) LAB.errs[k].textContent = 'This field is required'; } }
      document.getElementById('errors').textContent = bad ? 'Please complete the required fields.' : '';
      if (bad) return;
      if (!last) { n++; show(); return; }
      await fetch('/submit?site=' + P.site, { method: 'POST', body: JSON.stringify(LAB.values) });
      app.innerHTML = '<h1>Application submitted</h1><p>Thank you for applying. We have received your application.</p>';
    });
    nav.append(next); app.append(nav);
  };
  show();
}

function buildPage(P) {
  if (P.steps) return buildWizard(P);
  const app = document.getElementById('app'); app.innerHTML = '';
  app.append(el('h1', { text: P.title }), el('div', { id: 'errors', role: 'alert', style: 'color:#b00' }));
  const host = P.modal ? el('div', { role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Apply for this job', id: 'dlg',
    style: 'position:fixed;inset:5% 15%;background:#fff;border:2px solid #333;overflow:auto;padding:16px;z-index:50' }) : el('div');
  if (P.modal) {   // the job page behind, its own Apply button, and a dialog that closes on Escape (DataArt, LinkedIn)
    app.append(el('p', { text: P.jobText || 'We are hiring. Read the job and apply.' }));
    const again = el('button', { type: 'button', text: 'Apply for the job' }); app.append(again);
    for (let k = 0; k < 40; k++) app.append(el('p', { text: 'About us paragraph ' + k + ': we build software. '.repeat(6) }));
    const back = el('div', { style: 'position:fixed;inset:0;background:rgba(0,0,0,.35);z-index:40' });
    const open = () => { app.append(back, host); };
    again.addEventListener('click', open);
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && document.body.contains(host) && !openPop) { host.remove(); back.remove(); LAB.values.__dialog_closed = (LAB.values.__dialog_closed || 0) + 1; } });
    host.append(el('h2', { text: 'Apply for the vacancy' }), el('button', { type: 'button', text: 'Close', onclick: '' }));
    host.lastChild.addEventListener('click', () => { host.remove(); back.remove(); });
    setTimeout(open, 50);
  }
  for (const f of P.fields) { const make = W[f.kind]; host.append(make ? make(f) : el('p', { text: 'unknown widget ' + f.kind })); }
  const btn = el('button', { type: 'button', text: P.submit || 'Submit application', style: 'margin-top:16px;padding:8px 18px' });
  btn.addEventListener('click', async () => {
    let bad = 0;
    for (const k of Object.keys(LAB.req)) { const v = LAB.values[k]; const empty = v === undefined || v === '' || v === false || (Array.isArray(v) && !v.length);
      if (empty) { bad++; if (LAB.errs[k]) LAB.errs[k].textContent = 'This field is required'; if (LAB.ctrls[k]) LAB.ctrls[k].setAttribute('aria-invalid', 'true'); } }
    document.getElementById('errors').textContent = bad ? 'Please fix ' + bad + ' error(s) before submitting.' : '';
    if (bad) return;
    await fetch('/submit?site=' + P.site, { method: 'POST', body: JSON.stringify(LAB.values) });
    app.innerHTML = '<h1>Application submitted</h1><p>Thank you for applying. We have received your application.</p>';
  });
  host.append(btn);
  if (!P.modal) app.append(host);
}
