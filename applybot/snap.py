"""Page-state reader: turns what is on the screen into a compact, structured description (no AI, no screenshots).

snapshot(page) -> {
  url, host, title, headings[], text (visible text, trimmed), dialog (True when a modal holds the form),
  fields[]  : {id, frame, kind (text|textarea|select|radio|checkbox|combo|file|date|password|email|tel|number|code),
               label, required, value, invalid, error, options[], opt_ids[], placeholder, name, autocomplete, maxlength, checked}
  buttons[] : {id, frame, text, disabled, primary, link}
  errors[]  : visible error messages
}
Every interactive element is stamped data-fp="<frame>.<n>" so the engine can find it again with a plain locator.
"""
from __future__ import annotations

JS = r"""
(frameNo) => {
  // Open shadow roots are searched too (SmartRecruiters' "I'm interested" button and many career widgets live in
  // web components; Nov 18 dry run saw only the cookie buttons). Hosts are found once per snapshot.
  const hosts = []; { const seen = new Set(), todo = [document]; while (todo.length) { const n = todo.pop(); for (const e of n.querySelectorAll('*')) if (e.shadowRoot && !seen.has(e)) { seen.add(e); hosts.push(e); todo.push(e.shadowRoot); } } }
  const q = (s, r = document) => {
    const out = Array.from(r.querySelectorAll(s));
    for (const h of hosts) if (r === document || (r.contains && r.contains(h)) || (r.host && r.contains(h))) out.push(...h.shadowRoot.querySelectorAll(s));
    return out;
  };
  const vis = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none' || +cs.opacity === 0) return false;
    if (el.closest('[aria-hidden="true"]') && !el.closest('dialog[open],[role=dialog],[aria-modal=true]')) return false;
    return r.width > 1 && r.height > 1;
  };
  const txt = (el) => (el ? (el.innerText || el.textContent || '') : '').replace(/\s+/g, ' ').trim();
  const dlgs = q('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]').filter(vis).filter((d) => txt(d).length > 20)
    .filter((d) => !(/cookie|privacy notice|consent preferences|your privacy choices/i.test(txt(d).slice(0, 400)) && !d.querySelector('input:not([type=hidden]):not([type=checkbox]),textarea,select')));   // a cookie banner is not the form
  const root = dlgs.length ? dlgs[dlgs.length - 1] : document;
  const inRoot = (el) => root === document || root.contains(el);
  const usedStamps = new Set();   // a cloned block ("Add another education") copies data-fp: every element must still get its OWN id
  const stamp = (el) => { let v = el.getAttribute('data-fp'); if (!v || !v.startsWith(frameNo + '.') || usedStamps.has(v)) { window.__fpn = (window.__fpn || 0) + 1; v = frameNo + '.' + window.__fpn; el.setAttribute('data-fp', v); } usedStamps.add(v); return v; };

  const own = (l) => { const c = l.cloneNode(true); c.querySelectorAll('select,option,textarea,input,button,[role=listbox],ul').forEach((x) => x.remove()); return txt(c); };
  const CTRL = 'input:not([type=hidden]),textarea,select,[role=combobox],button[aria-haspopup]';
  const before = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);   // a is before b
  // A radio's OWN label ("Yes" / "No"): its <label for>, wrapping label, aria-label, else the text next to it. NOT the question block's label
  // (Workday: a two-radio formField made labelOf() return the question for both options -> options were [question, question], "No" could never be chosen).
  const optLabel = (el) => {
    const o = [];
    if (el.id) q('label[for="' + CSS.escape(el.id) + '"]').forEach((l) => o.push(own(l)));
    const w = el.closest('label'); if (w) o.push(own(w));
    const al = el.getAttribute('aria-label'); if (al && al.replace(/required|\*/ig, '').trim()) o.push(al);
    let sib = el.nextElementSibling; if (sib && !sib.querySelector(CTRL) && own(sib) && own(sib).length < 80) o.push(own(sib));
    const par = el.parentElement && el.parentElement.parentElement; if (par) { const l2 = q('label', par).find((x) => !x.contains(el) && !x.querySelector(CTRL) && own(x) && own(x).length < 80); if (l2) o.push(own(l2)); }
    return (o.find((x) => x && x.trim()) || '').trim();
  };
  let LSRC = '';
  const labelOf = (el) => { LSRC = ''; const r0 = labelOf0(el); return r0; };
  const labelOf0 = (el) => {
    const out = [];
    const mark = (src) => { if (out.some(Boolean) && !LSRC) LSRC = src; };
    // Workday: every question sits in its own formField block that holds the question text. A dropdown button's aria-label is only its CURRENT VALUE
    // + "Required" (" Accenture Required", " 11-15 Required"), never the question (CBA, Nov 19: the AI answered "10-15 years", "Accenture").
    const ffb = el.closest('[data-automation-id^=formField]');
    if (ffb && q(CTRL, ffb).length <= 2) {
      const l = q('label,legend,[data-automation-id*=label i]', ffb).filter((x) => !x.contains(el) && !x.querySelector(CTRL) && own(x))[0];
      if (l) out.push(own(l));
      mark('portal');
    }
    const lb = el.getAttribute('aria-labelledby');
    if (!out.some(Boolean) && lb) { const t = lb.split(/\s+/).map((i) => { const x = document.getElementById(i); return x ? own(x) : ''; }).filter(Boolean).join(' '); if (t) out.push(t); mark('labelledby'); }
    const al = el.getAttribute('aria-label'); if (!out.some(Boolean) && !el.matches('button[aria-haspopup]') && al && al.replace(/select one|required|\\*/ig, '').trim().length > 2) { out.push(al); mark('aria-label'); }
    if (!out.some(Boolean) && el.id) { q('label[for="' + CSS.escape(el.id) + '"]').forEach((l) => out.push(own(l))); mark('label'); }
    const wrap = el.closest('label'); if (!out.some(Boolean) && wrap) { out.push(own(wrap)); mark('label'); }
    if (!out.some(Boolean)) {   // a label / short text right before the control (siblings)
      let sib = el.previousElementSibling;
      for (let i = 0; i < 2 && sib && !out.some(Boolean); i++, sib = sib.previousElementSibling) {
        if (!sib.querySelector(CTRL) && own(sib) && own(sib).length < 120) out.push(own(sib));
      }
      mark('sibling');
    }
    if (!out.some(Boolean)) {   // nearest group label / the closest label or text BEFORE the control
      const fs = el.closest('fieldset'); if (fs) { const lg = fs.querySelector('legend'); if (lg) out.push(txt(lg)); }
      let up = el.parentElement;
      for (let i = 0; i < 4 && up && !out.some(Boolean); i++, up = up.parentElement) {
        if (q(CTRL, up).filter((c) => c !== el && !el.contains(c) && !c.contains(el)).length > 2) break;   // a container of many fields: labels in it are not ours
        // a <label for=X> of ANOTHER control is that control's question, never ours (form lab: an unlabelled box under "First name" got the first name)
        const ls = q('label,legend,[class*=label i],[data-automation-id*=label i]', up).filter((l) => !l.contains(el) && !l.querySelector(CTRL) && before(l, el) && own(l) && own(l).length < 200
                                                                                               && !(l.htmlFor && l.htmlFor !== el.id));
        if (ls.length) out.push(own(ls[ls.length - 1]));
      }
      mark('group');
    }
    if (!out.some(Boolean) && el.getAttribute('title')) { out.push(el.getAttribute('title')); mark('title'); }
    // a generic placeholder ("Pick a date", "Select...", "dd/mm/yyyy") says HOW to answer, not WHAT is asked: the text next to the box is the question
    // (Dec 4, Bosch SmartRecruiters: the work-history "From" / "To" boxes were read as "Pick a date" and the run stopped). Used only as a last resort.
    const GENERIC_PH = /^(pick|select|choose|enter|type|search|click|please|tap)\b|^(dd|mm|yyyy|yy)[\/\-. ]|^e\.?g\.?\b|^\W*$/i;
    if (!out.some(Boolean) && el.placeholder && !GENERIC_PH.test(el.placeholder.trim())) { out.push(el.placeholder); mark('placeholder'); }
    if (!out.some(Boolean)) {   // GEOMETRY: the closest short text right above (or left of) the control (custom web components keep the label in a separate cell)
      const r = el.getBoundingClientRect(); let best = '', bd = 1e9, up = el.parentElement;
      for (let i = 0; i < 6 && up && !best; i++, up = up.parentElement) {
        for (const c of up.querySelectorAll('label,legend,span,div,p,strong,b,h3,h4,td,th,dt')) {
          if (c.contains(el) || el.contains(c) || c.querySelector(CTRL) || c.closest('button,option,a,[role=listbox],[role=alert],[class*=error i]')) continue;
          if (c.tagName === 'LABEL' && c.htmlFor && c.htmlFor !== el.id) continue;   // another control's own label
          const t = own(c); if (t.length < 2 || t.length > 80 || /^(required|optional|clear|-?none-?|select( one)?|\*)$/i.test(t)) continue;
          const b2 = c.getBoundingClientRect(); if (b2.width < 2 || b2.height < 2) continue;
          const above = b2.bottom <= r.top + 6 && r.top - b2.bottom < 70 && b2.left < r.right && b2.right > r.left;
          const left = b2.right <= r.left + 6 && r.left - b2.right < 260 && b2.top < r.bottom && b2.bottom > r.top;
          if (!above && !left) continue;
          const d = above ? (r.top - b2.bottom) + Math.abs(b2.left - r.left) * 0.2 : (r.left - b2.right) + 30;
          if (d < bd) { bd = d; best = t; }
        }
      }
      if (best) { out.push(best.replace(/[ ]*[*:][ ]*$/, '')); mark('geometry'); }
    }
    if (!out.some(Boolean) && el.placeholder) { out.push(el.placeholder); mark('placeholder'); }   // last resort: a generic placeholder
    if (!out.some(Boolean)) {   // last resort: a test-id style attribute on the control or its wrappers ("manual_Last_Name" -> "Last Name")
      let n = el;
      for (let i = 0; i < 4 && n && !out.some(Boolean); i++, n = n.parentElement) {
        for (const at of ['data-zcqa', 'data-testid', 'data-qa', 'data-test', 'data-field', 'data-name']) {
          const v = n.getAttribute && n.getAttribute(at);
          if (v && /[A-Za-z]{3}/.test(v)) { out.push(v.replace(/^(manual|field|input|rec)[_-]/i, '').replace(/[_-]+/g, ' ').trim()); mark('testid'); break; }
        }
      }
    }
    return out.filter(Boolean)[0] || '';
  };
  const groupLabel = (el) => {
    const g = el.closest('fieldset,[role=radiogroup],[role=group]');
    if (g) { const lg = g.querySelector('legend') || (g.getAttribute('aria-labelledby') && document.getElementById(g.getAttribute('aria-labelledby').split(' ')[0])); if (lg && txt(lg)) return txt(lg); const al = g.getAttribute('aria-label'); if (al) return al; }
    // climb only while the container is still THIS field (form lab: the MM / YYYY boxes of "Start date of your most recent job" climbed to the
    // form itself and took the page's first label, "Date of birth", so the date of birth was typed into them)
    const own = g || el.parentElement;
    let up = el.parentElement;
    for (let i = 0; i < 5 && up; i++, up = up.parentElement) {
      const others = q(CTRL, up).filter((c) => c !== el && !(own && own.contains(c)) && !(el.name && c.name === el.name));   // same radio group = same field
      if (others.length) break;
      const l = up.querySelector(':scope > label, :scope > legend, :scope > [class*=label i], :scope > span, :scope > p, :scope > div > label');
      if (l && !l.contains(el) && !(l.htmlFor && l.htmlFor !== el.id && !(own && own.querySelector('#' + CSS.escape(l.htmlFor)))) && txt(l).length > 3 && txt(l).length < 250) return txt(l);
    }
    return '';
  };
  const ERRSEL = '[role=alert],[class*=error i],[id*=error i],[data-automation-id*=error i],[class*=invalid i],[class*=feedback i],[class*=danger i]';
  const PLACEHOLDERISH = /^(select|choose|please select|search)[\s.…]*(an? option|one)?[\s.…]*$/i;
  const errOf0 = (el) => {
    const d = el.getAttribute('aria-describedby');
    if (d && el.getAttribute('aria-invalid') === 'true') { const x = document.getElementById(d.split(' ')[0]); if (x && txt(x)) return txt(x).slice(0, 200); }
    // an error message belongs to a control when it sits right after it (siblings of the control or of its wrapper), never "the first error in the form"
    let node = el;
    for (let lvl = 0; lvl < 3 && node && node.parentElement; lvl++, node = node.parentElement) {
      let sib = node.nextElementSibling;
      for (let i = 0; i < 3 && sib; i++, sib = sib.nextElementSibling) {
        if (sib.matches('label,button,input,select,textarea') || sib.querySelector(CTRL)) break;
        const e = sib.matches(ERRSEL) ? sib : sib.querySelector(ERRSEL);
        if (e && vis(e) && txt(e) && txt(e).length < 200) return txt(e);
      }
    }
    let up = el.parentElement;
    for (let i = 0; i < 3 && up; i++, up = up.parentElement) {
      if (q(CTRL, up).filter((c) => c !== el && !el.contains(c) && !c.contains(el)).length > 1) break;
      const e = q(ERRSEL, up).find((x) => vis(x) && txt(x) && txt(x).length < 200 && !x.contains(el));
      if (e) return txt(e);
    }
    return '';
  };
  const errOf = (el) => { const e = errOf0(el); return PLACEHOLDERISH.test(e) ? '' : e; };
  // help text that tells what the field expects: aria-describedby, text right after the control, "Format: DD/MM/YYYY", "Max 500 characters"
  const hintOf = (el) => {
    const out = [];
    const d = el.getAttribute('aria-describedby');
    if (d) d.split(/\s+/).forEach((i) => { const x = document.getElementById(i); if (x) out.push(txt(x)); });
    // text right after the control (siblings, or after its wrapper): short, no control inside, not a label
    let node = el;
    for (let lvl = 0; lvl < 3 && node && node.parentElement; lvl++, node = node.parentElement) {
      let sib = node.nextElementSibling;
      for (let i = 0; i < 2 && sib; i++, sib = sib.nextElementSibling) {
        if (sib.matches('label,button,input,select,textarea,h1,h2,h3,fieldset') || sib.querySelector(CTRL)) break;
        const t = txt(sib); if (t && t.length < 200 && vis(sib)) out.push(t);
      }
      if (out.length) break;
    }
    let up = el.parentElement;
    for (let i = 0; i < 3 && up; i++, up = up.parentElement) {
      if (q(CTRL, up).filter((c) => c !== el && !el.contains(c) && !c.contains(el)).length > 1) break;
      q('small,[class*=hint i],[class*=help i],[class*=helper i],[class*=description i],[class*=instruction i],[class*=format i],[class*=caption i],[class*=sub-label i],[class*=sublabel i],[class*=form-text i],[class*=counter i],[class*=char i]', up)
        .filter((h) => !h.contains(el) && !h.querySelector(CTRL) && txt(h) && txt(h).length < 220).forEach((h) => out.push(txt(h)));
    }
    return [...new Set(out)].join(' | ').slice(0, 300);
  };
  const needsStar = (s) => /\*\s*$|\(required\)|\brequired\b/i.test(s || '');
  const HEADS = q('h1,h2,h3,h4,h5,legend,[role=heading],[data-automation-id*=Heading i],[class*=section-title i],[class*=sectionTitle i]').filter((h) => inRoot(h) && vis(h) && txt(h).length > 1 && txt(h).length < 90);
  const sectionOf = (el) => { let best = ''; for (const h of HEADS) { if (h.contains(el)) continue; if (before(h, el)) best = txt(h); } return best; };

  const fields = [];
  const seenRadio = new Set();
  // [role=listbox][aria-expanded]: a COLLAPSED listbox is a dropdown (Google Forms "Choose"; Dec 4 Knowledgesprint: the required question was
  // invisible to the runner, the AI named a field it did not have, the run looped)
  q('input,textarea,select,[role=combobox],[role=listbox][aria-haspopup],[role=listbox][aria-expanded],button[aria-haspopup=listbox],[role=radio],[role=checkbox],[contenteditable=true]').forEach((el) => {
    if (!inRoot(el)) return;
    const tag = el.tagName.toLowerCase(), type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && ['hidden', 'submit', 'button', 'image', 'reset'].includes(type)) return;   // (a <button type=button aria-haspopup=listbox> is a dropdown: kept)
    const isFile = type === 'file';
    const wdDate = el.getAttribute('data-automation-id') === 'dateSectionMonth-input';   // Workday date: invisible spin buttons (Month / Day / Year) under a drawn "MM / YYYY" label
    if (el.getAttribute('data-automation-id') === 'dateSectionYear-input' || el.getAttribute('data-automation-id') === 'dateSectionDay-input') return;   // one field per date: the Month box stands for it
    const wd = el.getAttribute('data-automation-id') === 'searchBox' || /selectinput|multiselect/.test(el.getAttribute('data-uxi-widget-type') || '');
    if (!isFile && !wd && !wdDate && !vis(el) && !(type === 'radio' || type === 'checkbox')) return;
    if (isFile ? false : (type === 'radio' || type === 'checkbox') && !vis(el) && !(el.labels && el.labels[0] && vis(el.labels[0])) && !vis(el.parentElement)) return;
    let kind = 'text';
    if (tag === 'textarea') kind = 'textarea';
    else if (tag === 'select') kind = 'select';
    else if (el.getAttribute('role') === 'combobox' || el.getAttribute('aria-haspopup') === 'listbox' || el.getAttribute('aria-autocomplete') === 'list' || el.getAttribute('role') === 'listbox') kind = 'combo';
    else if (type === 'radio' || el.getAttribute('role') === 'radio') kind = 'radio';
    else if (type === 'checkbox' || el.getAttribute('role') === 'checkbox') kind = 'checkbox';
    else if (isFile) kind = 'file';
    else if (wdDate) kind = 'date';
    else if (wd || (tag === 'input' && (el.getAttribute('placeholder') || '') === 'Search' && el.getAttribute('autocomplete') === 'off' && el.getAttribute('aria-required') !== null)) kind = 'combo';   // Workday: a search box whose pop-up list holds the options
    else if (['password', 'email', 'tel', 'number', 'date'].includes(type)) kind = type;
    else if (el.getAttribute('contenteditable') === 'true') kind = 'textarea';
    const ac = (el.getAttribute('autocomplete') || '').toLowerCase();
    let label = kind === 'radio' ? groupLabel(el) : labelOf(el);
    if (/^(month|day|year|mm|dd|yyyy|hour|minute)$/i.test((label || '').trim())) { const g = groupLabel(el); if (g && g.toLowerCase() !== label.trim().toLowerCase()) label = g + ' ' + label.trim(); }   // Taleo: two selects named Month / Year under a legend "Start Date"
    if (wdDate) {   // label = the group's name ("From", "To", "Start Date"); the display text under it shows what is filled
      const ff = el.closest('[data-automation-id^=formField]'); const fl = ff && ff.querySelector('label,legend');
      const m = (el.id || '').match(/(start|end|from|to|graduation|issue|expir)\w*date/i) || (el.id || '').match(/(start|end)/i);
      const g = (fl && txt(fl)) || groupLabel(el) || (m ? (/^(start|from)/i.test(m[1]) ? 'From (start date)' : /^(end|to)/i.test(m[1]) ? 'To (end date)' : m[1] + ' date') : '');
      if (g && !/^(month|year|day)$/i.test(g.trim())) label = g;
      const yr = el.closest('[data-automation-id*=dateInputWrapper],[data-automation-id*=formField]');
      el.__wdvalue = yr ? [...yr.querySelectorAll('input[role=spinbutton]')].map((i) => i.value || '').join('/').replace(/^\/+|\/+$/g, '') : '';
    }
    const lsrc = kind === 'radio' ? (label ? 'group' : '') : LSRC;
    const f = { frame: frameNo, kind, label: label.slice(0, 240), lsrc, section: sectionOf(el).slice(0, 80), name: el.getAttribute('name') || el.id || '', placeholder: (el.getAttribute('placeholder') || '').slice(0, 80),
                autocomplete: ac, maxlength: el.maxLength > 0 ? el.maxLength : 0, required: !!(el.required || el.getAttribute('aria-required') === 'true' || needsStar(label)),
                invalid: el.getAttribute('aria-invalid') === 'true' || (el.validity && !el.validity.valid && el.value !== ''), error: errOf(el),
                htype: type, hint: hintOf(el), inputmode: (el.getAttribute('inputmode') || '').toLowerCase(), pattern: (el.getAttribute('pattern') || '').slice(0, 120),
                minlength: el.minLength > 0 ? el.minLength : 0, min: el.getAttribute('min') || '', max: el.getAttribute('max') || '', step: el.getAttribute('step') || '',
                readonly: !!el.readOnly, disabled: !!el.disabled, title: (el.getAttribute('title') || '').slice(0, 120), validation: (el.validationMessage || '').slice(0, 160) };
    if (kind === 'radio') {
      // ONE question = the radios in the same group box (fieldset / radiogroup / group: what the browser itself reports as one group), else the
      // same name. Dec 4 (Jobvite, Tyler Technologies): every option was rendered twice (a hidden nameless radio + the real one); grouping by name
      // only made 3 "questions" out of one Yes/No, two of them could never be answered, and Send was never pressed.
      const gl = groupLabel(el) || '';
      const box = el.closest('fieldset,[role=radiogroup],[role=group]');
      let bid = '';
      if (box) { if (!box.getAttribute('data-fpr')) { window.__fpr = (window.__fpr || 0) + 1; box.setAttribute('data-fpr', frameNo + 'r' + window.__fpr); } bid = box.getAttribute('data-fpr'); }
      const key = bid ? 'b:' + bid : (el.name ? 'n:' + el.name + '|' + gl : (gl ? 'l:' + gl : ''));
      const optText = optLabel(el) || labelOf(el) || txt(el.parentElement);
      const isOn = el.checked || el.getAttribute('aria-checked') === 'true';
      if (key && seenRadio.has(key)) {
        const g = fields.find((x) => x._key === key);
        if (g) {
          const at = g.options.indexOf(optText);
          if (at >= 0) {   // the same option again (a hidden twin): keep the copy a person can see and click
            if (vis(el) && !g._ovis[at]) { g.opt_ids[at] = stamp(el); g._ovis[at] = true; if (at === 0) g.id = g.opt_ids[0]; }
          } else { g.options.push(optText); g.opt_ids.push(stamp(el)); g._ovis.push(vis(el)); }
          if (isOn) g.value = optText;
        }
        return;
      }
      if (key) seenRadio.add(key);
      f._key = key || ('u:' + Math.random());
      f.options = [optText]; f.opt_ids = [stamp(el)]; f._ovis = [vis(el)];
      f.value = isOn ? f.options[0] : '';
      f.id = f.opt_ids[0];
    } else {
      f.id = stamp(el);
      if (kind === 'select') { f.options = Array.from(el.options).map((o) => txt(o)).filter(Boolean); f.value = el.selectedIndex > 0 || (el.options[el.selectedIndex] && el.value) ? txt(el.options[el.selectedIndex]) : ''; if (/^(select|choose|please)/i.test(f.value)) f.value = ''; }
      else if (kind === 'checkbox') { f.checked = !!el.checked || el.getAttribute('aria-checked') === 'true'; f.value = f.checked ? 'true' : '';
        const g = el.closest('fieldset,[role=group],[role=checkboxgroup]') || (el.parentElement && el.parentElement.parentElement);
        if (g) { if (!g.getAttribute('data-fpg')) { window.__fpg = (window.__fpg || 0) + 1; g.setAttribute('data-fpg', frameNo + 'g' + window.__fpg); } f.grp = g.getAttribute('data-fpg'); } }
      else if (kind === 'combo') { f.value = (el.value !== undefined && el.tagName !== 'BUTTON' ? el.value : txt(el)).trim(); if (/^(select|choose|please|search)/i.test(f.value)) f.value = ''; f.options = [];
        if (!f.value) {   // react-select & co: the chosen value is shown in a sibling element, the input itself stays empty
          let up = el.parentElement;
          for (let i = 0; i < 5 && up && !f.value; i++, up = up.parentElement) {
            // never read another field's value: stop as soon as this level holds other controls (Dec 4, Genpact Workday: "Phone Device Type"
            // was read as "Microsoft Office", a chip of the skills box next to it, so an empty required field looked filled and the run looped)
            if (q(CTRL, up).filter((c) => c !== el && !el.contains(c)).length > 0) break;
            const sv = up.querySelector('[class*=single-value i],[class*=singleValue i],[class*=multi-value__label i],[class*=selected-value i],[class*=SelectedValue i]');
            if (sv && txt(sv) && !/^(select|choose)/i.test(txt(sv))) f.value = txt(sv);
            // chip / pill selections (Workday selectedItem, MUI / generic chips): what the control HOLDS is the text of its chips. Without this a chosen
            // value looked like an empty field, so the agent kept re-typing it (and finally accepted whatever row was first)
            if (!f.value) { const chips = Array.from(up.querySelectorAll('[data-automation-id=selectedItem],[class*=chip i],[class*=pill i],[class*=token i]')).map(txt).filter((x) => x && x.length < 200 && !/^(select|choose|search)/i.test(x)); if (chips.length) f.value = chips.join('; '); }
            if (q(CTRL, up).filter((c) => c !== el && !el.contains(c)).length > 2) break;
          }
        } }
      else if (kind === 'file') {
        f.value = (el.files && el.files.length) ? el.files[0].name : '';
        if (!f.value) {   // Dec 4 (Ashby): the page shows the uploaded file ("resume.pdf", Replace / Delete file) and EMPTIES the input: that slot is filled
          let up2 = el.parentElement;
          for (let i = 0; i < 4 && up2 && !f.value; i++, up2 = up2.parentElement) {
            if (q('input[type=file]', up2).length > 1) break;
            const t2 = txt(up2);
            const m2 = t2.match(/[\w ()\-.,]{1,80}\.(pdf|docx?|rtf|txt|odt)\b/i);
            if (m2) f.value = m2[0].trim();
            else if (q('button,[role=button],a', up2).some((b) => /^(replace|delete file|remove file|change file)\b/i.test(txt(b) || b.getAttribute('aria-label') || ''))) f.value = '(file attached)';
          }
        }
        // The upload button's own label ("Attach", "Choose file") says nothing: the slot's name is the heading above it
        // ("Resume/CV", "Cover Letter"). Walk up a few levels to the nearest heading / label that is not a button word.
        let up = el.parentElement, head = '';
        for (let i = 0; i < 5 && up && !head; i++, up = up.parentElement) {
          for (const h of q('label,legend,h1,h2,h3,h4,h5,[class*=label i],[class*=title i]', up)) {
            const t = own(h) || txt(h);
            if (t && t.length < 80 && !/^(attach|choose|upload|browse|dropbox|google drive|enter manually|or|remove|select file|drag)/i.test(t)) { head = t; break; }
          }
        }
        f.heading = head;
      }
      else f.value = wdDate ? (el.__wdvalue || '') : (el.value !== undefined ? el.value : txt(el));
      if (wdDate) { f.htype = 'wd-date'; f.placeholder = 'MM/YYYY'; f.hint = 'type month and year, e.g. 08/2026'; }
    }
    const ffb = el.closest('[data-automation-id^=formField]');   // Workday: every dropdown is a "searchBox"; the owning formField-* block tells them apart
    if (ffb) f.block = ffb.getAttribute('data-automation-id') + '#' + (ffb.id || '');
    fields.push(f);
  });
  fields.forEach((f) => { delete f._key; delete f._ovis; });

  const buttons = [];
  q('button,[role=button],input[type=submit],input[type=button],a[href],a[role=button],[data-automation-id*=Button i]').forEach((el) => {
    if (!inRoot(el) || !vis(el)) return;
    if (el.getAttribute('aria-haspopup') === 'listbox' || el.getAttribute('role') === 'combobox') return;
    const t = (el.getAttribute('aria-label') || txt(el) || el.value || el.title || '').replace(/\s+/g, ' ').trim().slice(0, 80);
    if (!t) return;
    const isLink = el.tagName === 'A';
    if (isLink && !/\b(apply|add|another|interested|continue|next|submit|sign ?in|log ?in|create|register|sign ?up|start|proceed|review|manually|resume|upload|verify|finish|send|privacy|terms|statement|agreement|policy|conditions|accept)\b/i.test(t)) return;
    // pressed / selected state of toggle buttons (Yes / No pills): without it an answered question looked unanswered and the runner clicked
    // Yes, No, No... forever (Dec 4, OpenAI on Ashby; Oracle HCM pills before)
    // only answer-like buttons (Yes / No / an option) can be 'selected'; an 'active' class on Submit / Next must never stop it being pressed
    const toggleLike = t.length < 40 && !/submit|next|continue|apply|save|send|review|upload|sign|log ?in|create|add|delete|remove|replace|cancel|back/i.test(t);
    const pressed = toggleLike && (el.getAttribute('aria-pressed') === 'true' || el.getAttribute('aria-checked') === 'true' || el.getAttribute('aria-selected') === 'true'
      || /(^|[\s_-])(selected|active|checked|is-selected|isSelected|_selected|--selected|toggled|on)([\s_-]|$)/.test((el.className && el.className.toString()) || ''));
    buttons.push({ id: stamp(el), frame: frameNo, text: t, pressed, disabled: !!(el.disabled || el.getAttribute('aria-disabled') === 'true'), link: isLink, href: isLink ? (el.href || '') : '',
                   primary: /primary|submit|next|continue|apply/i.test((el.className && el.className.toString()) + ' ' + (el.getAttribute('data-automation-id') || '')) });
  });
  const errors = q('[role=alert],[class*=error i],[class*=alert-danger i],[data-automation-id*=error i],[aria-live=assertive]').filter((e) => inRoot(e) && vis(e)).map(txt).filter((s) => s && s.length < 220);
  const headings = q('h1,h2,h3,[role=heading]').filter((e) => inRoot(e) && vis(e)).map(txt).filter(Boolean).slice(0, 6);
  const captcha = q('iframe[src*=recaptcha],iframe[src*=hcaptcha],iframe[src*=turnstile],iframe[src*=captcha],[class*=g-recaptcha],[class*=h-captcha],[id*=captcha i]').some(vis);
  return { frame: frameNo, url: location.href, title: document.title, headings, text: txt(root === document ? document.body : root).slice(0, 3500), dialog: dlgs.length > 0,
           fields, buttons, errors: [...new Set(errors)].slice(0, 6), captcha };
}
"""


def snapshot(page) -> dict:
    """Merge the snapshots of the page and its (visible) frames."""
    snaps = []
    for i, fr in enumerate(page.frames[:8]):
        try:
            if fr != page.main_frame:
                el = fr.frame_element()
                if not el.is_visible():
                    continue
            s = fr.evaluate(JS, i)
            if i == 0 or s["fields"] or s["buttons"] or len((s.get("text") or "").strip()) > 15:   # a frame with only TEXT matters too: an embedded form's "Application submitted" 
                snaps.append((fr, s))
        except Exception:  # noqa: BLE001 - a frame that navigated away
            continue
    main = snaps[0][1] if snaps else {"url": page.url, "title": "", "headings": [], "text": "", "fields": [], "buttons": [], "errors": [], "dialog": False, "captcha": False}
    out = dict(main)
    out["frames"] = {str(s["frame"]): fr for fr, s in snaps}
    for fr, s in snaps[1:]:
        out["fields"] = out["fields"] + s["fields"]
        out["buttons"] = out["buttons"] + s["buttons"]
        out["errors"] = out["errors"] + s["errors"]
        out["text"] = (out["text"] + " " + s["text"])[:5000]
        out["headings"] = list(out.get("headings") or []) + list(s.get("headings") or [])
        out["captcha"] = out["captcha"] or s["captcha"]
        out["dialog"] = out["dialog"] or s["dialog"]
    from urllib.parse import urlparse
    out["host"] = (urlparse(out["url"]).hostname or "").removeprefix("www.")
    out["fp_page"] = page
    annotate(out["fields"])
    return out


# How sure are we that a field's question was read right? (the label source, best first). "none" = nothing but an id / test attribute:
# such a field is never filled (a value would be a positional guess: Jansoft Zoho, Nov 23).
_CONF = {"portal": "high", "labelledby": "high", "aria-label": "high", "label": "high", "group": "medium", "sibling": "medium",
         "title": "medium", "placeholder": "low", "geometry": "low", "testid": "none"}


def annotate(fields: list[dict]) -> None:
    """q_conf per field, and `entry` = the index of this field among same-named fields of the same section (the 2nd "Company" box in Work
    Experience is entry 1 = the profile's second job). Also marks native selects as complete option lists."""
    import re as _re

    seen: dict[tuple, int] = {}
    for f in fields:
        if f.get("kind") == "radio":
            f["q_conf"] = "high" if (f.get("label") or "").strip() else "none"
        elif f.get("kind") == "file":
            f["q_conf"] = "high"
        else:
            f["q_conf"] = _CONF.get(f.get("lsrc") or "", "none" if not (f.get("label") or "").strip() else "medium")
        base = _re.sub(r"[\s#\d]+$", "", (f.get("section") or "").lower()).strip()
        key = (base, _re.sub(r"[^a-z]", "", (f.get("label") or "").lower())[:40], f.get("kind"))
        f["entry"] = seen.get(key, 0)
        seen[key] = f["entry"] + 1
        if f.get("kind") == "select":
            f["options_complete"] = True


def locate(snap: dict, ident: str):
    """Playwright locator of a stamped element (ident like '0.12')."""
    frame_no = ident.split(".")[0]
    fr = snap["frames"].get(frame_no) or snap["fp_page"].main_frame
    return fr.locator(f'[data-fp="{ident}"]').first


def state_key(snap: dict) -> str:
    """Changes when anything the user would notice changes (used to detect 'no progress')."""
    f = "|".join(f"{x['id']}={x['value']}" for x in snap["fields"])
    b = "|".join(x["text"] + ("*" if x.get("pressed") else "") for x in snap["buttons"])   # a toggle that became selected IS progress
    return f"{snap['url']}#{'/'.join(snap['headings'][:2])}#{b}#{f}#{len(snap['errors'])}"
