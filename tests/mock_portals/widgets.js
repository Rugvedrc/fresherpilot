/* Widget kit that imitates the nasty parts of real career sites (Workday-style listbox buttons with dynamic ids, search typeaheads that
   search only on Enter, portal-rendered popups, chip multiselects, month/year spinbuttons, repeatable blocks, required-field validation). */
const FP = { values: {}, errors: {}, v: new URLSearchParams(location.search).get('v') || '1', required: {} };
const rid = () => 'x' + Math.random().toString(36).slice(2, 9);
const el = (tag, attrs = {}, kids = []) => { const e = document.createElement(tag); for (const [k, v] of Object.entries(attrs)) { if (k === 'text') e.textContent = v; else if (k === 'html') e.innerHTML = v; else e.setAttribute(k, v); } for (const c of [].concat(kids)) if (c) e.append(c); return e; };
let openPopup = null;
function closePopup() { if (openPopup) { openPopup.remove(); openPopup = null; } document.querySelectorAll('[aria-expanded=true]').forEach(x => x.setAttribute('aria-expanded', 'false')); }
document.addEventListener('mousedown', (ev) => { if (openPopup && !openPopup.contains(ev.target) && !ev.target.closest('[aria-haspopup],[role=combobox]')) closePopup(); });
function popupFor(anchor, rows, onPick, opts = {}) {
  closePopup();
  const ul = el('ul', { role: 'listbox', 'data-automation-id': 'activeListContainer' });
  ul.style.cssText = 'position:absolute;z-index:999;background:#fff;border:1px solid #888;margin:0;padding:0;list-style:none;max-height:240px;overflow:auto;min-width:260px';
  const r = anchor.getBoundingClientRect(); ul.style.left = (r.left + scrollX) + 'px'; ul.style.top = (r.bottom + scrollY) + 'px';
  const paint = (from) => {
    ul.innerHTML = '';
    const slice = opts.virtual ? rows.slice(from, from + 10) : rows;   // virtualized: only 10 rows exist in the DOM
    if (!slice.length) ul.append(el('li', { role: 'option', 'aria-disabled': 'true', text: 'No matches found' }));
    if (opts.virtual) { const top = el('li', { 'aria-hidden': 'true' }); top.style.height = from * 28 + 'px'; ul.append(top); }
    for (const t of slice) { const li = el('li', { role: 'option', 'data-automation-id': 'promptOption', text: t }); li.style.cssText = 'padding:0 10px;height:28px;line-height:28px;box-sizing:border-box;cursor:pointer'; li.addEventListener('click', () => { onPick(t); closePopup(); }); ul.append(li); }
    if (opts.virtual) { const pad = el('li', { 'aria-hidden': 'true' }); pad.style.height = Math.max(0, rows.length - from - 10) * 28 + 'px'; ul.append(pad); }
  };
  paint(0);
  if (opts.virtual) ul.addEventListener('scroll', () => { const st = ul.scrollTop, from = Math.floor(st / 28); paint(from); ul.scrollTop = st; });   // rows are RECYCLED while scrolling, like react-window
  document.body.append(ul); openPopup = ul; anchor.setAttribute('aria-expanded', 'true'); return ul;
}
function block(label, key, req, control, extra) {
  const id = rid();
  const wrap = el('div', { 'data-automation-id': 'formField-' + key, class: 'field' });
  wrap.style.margin = '12px 0';
  const lab = el('label', { for: id, text: label + (req ? ' *' : '') }); lab.style.display = 'block';
  wrap.append(lab); control.id = id; wrap.append(control);
  const err = el('div', { role: 'alert', class: 'err' }); err.style.color = '#b00'; wrap.append(err);
  FP.required[key] = { req, wrap, err, control };
  return wrap;
}
function textField(label, key, req, type = 'text') {
  const i = el('input', { type, name: rid(), 'data-automation-id': 'textInput-' + key });
  i.addEventListener('input', () => FP.values[key] = i.value);
  return block(label, key, req, i);
}
function areaField(label, key, req) { const i = el('textarea', { rows: 3 }); i.addEventListener('input', () => FP.values[key] = i.value); return block(label, key, req, i); }
function selectField(label, key, req, options) {
  const s = el('select', { name: rid() }, [el('option', { value: '', text: 'Select...' }), ...options.map(o => el('option', { value: o, text: o }))]);
  s.addEventListener('change', () => FP.values[key] = s.value); return block(label, key, req, s);
}
function listboxField(label, key, req, options, opts = {}) {   // Workday dropdown: a BUTTON that opens a popup list; its text shows the value
  const b = el('button', { type: 'button', 'aria-haspopup': 'listbox', 'aria-expanded': 'false', text: 'Select One' });
  b.addEventListener('click', () => { if (b.getAttribute('aria-expanded') === 'true') { closePopup(); return; } popupFor(b, options, (t) => { b.textContent = t; FP.values[key] = t; }, opts); });
  return block(label, key, req, b);
}
function typeaheadField(label, key, req, source, opts = {}) {   // search list: nothing shows until you type + Enter; selection becomes a chip, input stays empty
  const wrap = el('div'); const chips = el('div'); const i = el('input', { type: 'text', role: 'combobox', placeholder: 'Search', enterkeyhint: 'search', 'aria-expanded': 'false', autocomplete: 'off' });
  wrap.setAttribute('data-automation-id', 'multiSelectContainer'); wrap.append(chips, i);
  const sel = []; FP.values[key] = opts.multi ? sel : '';
  const run = () => { const q = i.value.trim().toLowerCase(); if (!q) return; const rows = source.filter(s => s.toLowerCase().includes(q)).slice(0, opts.maxRows || 50); popupFor(i, rows, (t) => { if (opts.multi) sel.push(t); else { sel.length = 0; sel.push(t); FP.values[key] = t; } chips.innerHTML = ''; sel.forEach(x => chips.append(el('div', { 'data-automation-id': 'selectedItem', text: x }))); i.value = ''; }, { virtual: opts.virtual }); };
  i.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); run(); } });
  if (opts.live) i.addEventListener('input', () => setTimeout(run, 250));
  return block(label, key, req, wrap);
}
function radioField(label, key, req, options) {
  const g = el('div', { role: 'radiogroup' }); const nm = rid();
  options.forEach(o => { const id = rid(); const r = el('input', { type: 'radio', name: nm, id, value: o }); r.addEventListener('change', () => FP.values[key] = o); g.append(r, el('label', { for: id, text: o })); });
  const w = block(label, key, req, g); w.querySelector('label').removeAttribute('for'); return w;
}
function checkField(label, key, req) { const c = el('input', { type: 'checkbox' }); c.addEventListener('change', () => FP.values[key] = c.checked); return block(label, key, req, c); }
function dateField(label, key, req) {   // Workday date: two spinbuttons (Month, Year)
  const w = el('div', { 'data-automation-id': 'dateInputWrapper' }); const m = el('input', { role: 'spinbutton', 'aria-label': 'Month', 'data-automation-id': 'dateSectionMonth-input', placeholder: 'MM', size: 2 });
  const y = el('input', { role: 'spinbutton', 'aria-label': 'Year', 'data-automation-id': 'dateSectionYear-input', placeholder: 'YYYY', size: 4 });
  const upd = () => FP.values[key] = (m.value && y.value) ? y.value + '-' + m.value.padStart(2, '0') : '';
  m.addEventListener('input', () => { m.value = m.value.replace(/\D/g, '').slice(0, 2); if (m.value.length === 2) y.focus(); upd(); }); y.addEventListener('input', () => { y.value = y.value.replace(/\D/g, '').slice(0, 4); upd(); });
  w.append(m, ' / ', y); return block(label, key, req, w);
}
function fileField(label, key, req) { const f = el('input', { type: 'file' }); f.addEventListener('change', () => FP.values[key] = f.files.length ? f.files[0].name : ''); return block(label, key, req, f); }
function validate() {
  let bad = 0; const names = [];
  for (const [k, r] of Object.entries(FP.required)) {
    if (!document.body.contains(r.wrap)) continue;
    const v = FP.values[k]; const empty = !r.req ? false : (Array.isArray(v) ? !v.length : (v === undefined || v === '' || v === false));
    r.err.textContent = empty ? 'The field ' + (r.wrap.querySelector('label').textContent.replace(' *', '')) + ' is required and must have a value.' : '';
    if (empty) { bad++; names.push(k); r.wrap.querySelector('input,button,select,textarea').setAttribute('aria-invalid', 'true'); }
  }
  const box = document.getElementById('errors'); if (box) box.textContent = bad ? 'Errors Found: ' + bad : '';
  return bad === 0;
}
async function postResult(site) { await fetch('/submit?site=' + site, { method: 'POST', body: JSON.stringify(FP.values) }); }
