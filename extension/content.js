// FresherPilot Autofill: scans the application form in this frame, asks the local app for
// answers, and fills them in. It never clicks Submit; the user reviews and submits.
(() => {
  if (window.__jobFinderFill) return; // already injected in this frame

  const FILLED = "2px solid #16a34a";
  const REVIEW = "2px solid #f59e0b";
  const SKIP_TYPES = new Set(["hidden", "submit", "button", "image", "reset", "password", "search", "range", "color"]);
  const RESUME_LABEL = /resume|résumé|\bcv\b|curriculum/i;

  const clean = (t) => String(t || "").replace(/\s+/g, " ").trim();
  const textOf = (node) => clean(node ? node.innerText || node.textContent : "");
  // The auto-apply runner provides window.__jfSend; inside the extension, chrome.runtime is used.
  const send = (msg) =>
    window.__jfSend
      ? window.__jfSend(msg).then((res) => {
          if (!res || !res.ok) throw new Error(res ? res.error : "No response");
          return res.data;
        })
      : new Promise((resolve, reject) =>
      chrome.runtime.sendMessage(msg, (res) => {
        if (chrome.runtime.lastError) return reject(new Error(chrome.runtime.lastError.message));
        if (!res || !res.ok) return reject(new Error(res ? res.error : "No response from extension"));
        resolve(res.data);
      })
    );
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // Many ATS forms (Workday parts, SuccessFactors, web-component sites) put fields inside shadow roots,
  // which document.querySelectorAll can't see. These helpers search the page and every open shadow root.
  function roots() {
    const out = [document];
    const walk = (root) => {
      for (const el of root.querySelectorAll("*")) {
        if (el.shadowRoot) {
          out.push(el.shadowRoot);
          walk(el.shadowRoot);
        }
      }
    };
    walk(document);
    return out;
  }
  let rootCache = null;
  const qsa = (sel) => (rootCache || roots()).flatMap((r) => [...r.querySelectorAll(sel)]);
  const rootOf = (el) => (el && el.getRootNode && el.getRootNode().querySelector ? el.getRootNode() : document);
  const byId = (el, id) => {
    const root = rootOf(el);
    return (root.getElementById && root.getElementById(id)) || document.getElementById(id);
  };

  // ---------------------------------------------------------------- visibility / labels

  function isVisible(el) {
    if (!el.isConnected) return false;
    const s = getComputedStyle(el);
    if (s.display === "none" || s.visibility === "hidden") return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }

  // Radios/checkboxes are often hidden behind styled labels: visible if they or their label are.
  // A date-picker box is often readOnly (typing is meant to go through its calendar), but its value can be set and most pickers read it
  // back (Dec 4, InfoCepts: Date of Birth was skipped as readOnly, the eyes clicked the calendar 3 times and the job was set aside).
  function isDateBox(el) {
    if (el.tagName !== "INPUT") return false;
    if (/^(date|datetime-local|month)$/i.test(el.type || "")) return true;
    const hint = [el.placeholder, el.name, el.id, el.getAttribute("aria-label"), el.className,
      ...(el.labels ? [...el.labels].map((l) => l.innerText) : [])].join(" ");
    return /\b(date|dob|birth|d\.?o\.?b)\b|dd[\/\-.]mm|mm[\/\-.]dd|yyyy|datepicker|date-picker/i.test(hint);
  }
  function isUsable(el) {
    if (el.disabled) return false;
    if (el.readOnly && !isDateBox(el)) return false;
    if (el.type === "file") return true;
    if (isVisible(el)) return true;
    if ((el.type === "radio" || el.type === "checkbox") && el.labels) return [...el.labels].some(isVisible);
    return false;
  }

  // Text of a container minus its form controls: usually the question being asked.
  function containerText(container) {
    const clone = container.cloneNode(true);
    clone.querySelectorAll("input,select,textarea,option,button,script,style,svg,[role=option],[role=listbox]").forEach((n) => n.remove());
    return clean(clone.textContent);
  }

  function nearbyQuestion(el, maxControls = 1) {  // 1 = only containers holding just this control (never a neighbour's question)
    let node = el;
    for (let i = 0; i < 6 && node; i++) {
      node = node.parentElement;
      if (!node || node === document.body) break;
      const controls = node.querySelectorAll("input:not([type=hidden]),select,textarea").length;
      if (controls > maxControls) break;
      const t = containerText(node);
      if (t.length >= 2) return t.slice(0, 300);
    }
    return "";
  }

  // The QUESTION of a control, the way a screen reader reads it (W3C accessible name): aria-labelledby alone, else aria-label, else its
  // <label>, else title, else placeholder; then (lower trust) the text of a container that holds only this control. A question is never
  // made of the input's name/id ("radio-button": 23 Naukri questions reached the AI with no question, Nov 24 audit). The source is kept:
  // the server never answers a field whose question could not be read.
  let lastSrc = "";
  function labelFor(el) {
    lastSrc = "";
    const chat = chatQuestion(el);
    if (chat) { lastSrc = "chat"; return chat.slice(0, 300); }
    const ids = el.getAttribute("aria-labelledby");
    if (ids) {
      const t = clean(ids.split(/\s+/).map((id) => textOf(byId(el, id))).join(" "));
      if (t) { lastSrc = "labelledby"; return t.slice(0, 300); }
    }
    const aria = clean(el.getAttribute("aria-label"));
    if (aria && !/^(search|select|choose|type here)$/i.test(aria)) { lastSrc = "aria-label"; return aria.slice(0, 300); }
    if (el.labels && el.labels.length) {
      const t = clean([...el.labels].map(textOf).join(" "));
      if (t) { lastSrc = "label"; return t.slice(0, 300); }
    }
    if (el.id) {  // <label for=id> that el.labels misses (e.g. across a shadow root)
      const lab = rootOf(el).querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lab && textOf(lab)) { lastSrc = "label"; return textOf(lab).slice(0, 300); }
    }
    const near = nearbyQuestion(el);
    if (near) { lastSrc = "nearby"; return near; }
    const tp = clean(el.getAttribute("title") || el.placeholder || el.getAttribute("data-placeholder") || "");
    if (tp && !/^(type here|search|select|choose)/i.test(tp)) { lastSrc = "placeholder"; return tp.slice(0, 300); }
    return "";
  }
  const CONF = { chat: "high", labelledby: "high", "aria-label": "high", label: "high", legend: "high", nearby: "medium", group: "medium", placeholder: "low" };
  const confOf = (src, label) => (label ? CONF[src] || "low" : "none");

  // Chat-style question boxes (Naukri's recruiter questions, many ATS chatbots): the box itself is labelled with a greeting or nothing;
  // the CURRENT question is the newest bot message above it. Works for text boxes AND radio / checkbox answers in the same drawer.
  function chatQuestion(el) {
    const box = el.closest('[class*="chatbot" i], [class*="chat-bot" i], [class*="Drawer" i] [class*="chat" i], [id*="chatbot" i]');
    if (!box) return "";
    // Dec 4: Naukri can draw the newest question in the SAME bubble as the answer box; skipping bubbles that hold the box left the greeting
    // ("Hi ..., kindly answer all the recruiter's questions") as "the question" and the job was set aside. The newest bubble wins (its own
    // text minus the box), and the greeting is never a question.
    const GREETING = /thank you for showing interest|kindly answer all the recruiter|answer all the recruiter.s questions/i;
    const all = [...box.querySelectorAll('[class*="botMsg" i], [class*="bot-msg" i], [class*="botItem" i], [class*="bot_msg" i], [class*="msg" i][class*="bot" i]')]
      .filter((m) => isVisible(m) && clean(m.innerText).length > 3);
    if (all.length) {
      const last = all[all.length - 1];
      let t = clean(last.innerText);
      if (last.contains(el)) t = clean(t.replace(clean(el.innerText || el.value || ""), ""));
      if (t.length > 3 && !GREETING.test(t)) return t.slice(0, 300);
    }
    const lines = (box.innerText || "").split(/[\r\n]+/).map(clean).filter((l) => l.length > 8 && !/^(save|skip|send|type here)/i.test(l));
    const q = [...lines].reverse().find((l) => /\?\s*$/.test(l) && !GREETING.test(l));
    return q ? q.slice(0, 300) : "";
  }

  // The section a field belongs to (nearest heading / legend before it): repeated blocks (Education 1, Education 2) are told apart by it.
  function sectionOf(el) {
    const heads = qsa("h1,h2,h3,h4,legend,[role=heading]").filter((h) => isVisible(h) && clean(h.innerText).length > 1 && clean(h.innerText).length < 90);
    let best = "";
    for (const h of heads) if (!h.contains(el) && (h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)) best = clean(h.innerText);
    return best.slice(0, 80);
  }

  // Controls that are never part of an application: the site's own search / navigation boxes ("What" / "Where" on Indeed were filled).
  function outOfScope(el) {
    if ((el.getAttribute("type") || "").toLowerCase() === "search") return true;
    return !!el.closest('nav, header, [role=search], [role=banner], [role=navigation], form[role=search], [class*="search-box" i], [class*="searchbar" i], [id*="search" i][class*="header" i]');
  }

  function hintFor(el) {
    const ids = el.getAttribute("aria-describedby");
    return ids ? ids.split(/\s+/).map((id) => textOf(byId(el, id))).join(" ").slice(0, 300) : "";
  }

  function isRequired(el, label) {
    return el.required || el.getAttribute("aria-required") === "true" || /\*\s*$/.test(label);
  }

  // Question for a group of radios/checkboxes: legend, radiogroup label, or text around the group.
  function groupQuestion(els) {
    const first = els[0];
    const chat = chatQuestion(first);
    if (chat) return chat;
    const fieldset = first.closest("fieldset");
    if (fieldset) {
      const legend = fieldset.querySelector("legend");
      if (legend && textOf(legend)) return textOf(legend).slice(0, 300);
    }
    const group = first.closest("[role=radiogroup],[role=group]");
    if (group) {
      const l = group.getAttribute("aria-label") || (group.getAttribute("aria-labelledby") || "").split(/\s+/).map((id) => textOf(byId(group, id))).join(" ");
      if (clean(l)) return clean(l).slice(0, 300);
    }
    // Smallest ancestor that contains every option, minus the option labels.
    let node = first.parentElement;
    while (node && node !== document.body && !els.every((e) => node.contains(e))) node = node.parentElement;
    for (let i = 0; i < 3 && node && node !== document.body; i++, node = node.parentElement) {
      const optionText = new Set(els.map(optionLabel));
      let t = containerText(node);
      optionText.forEach((o) => (t = t.replace(o, " ")));
      t = clean(t);
      if (t.length >= 2) return t.slice(0, 300);
    }
    return "";   // never the input's name ("radio-button"): no readable question = the field is not answered by guessing
  }

  function optionLabel(el) {
    if (el.labels && el.labels.length && textOf(el.labels[0])) return textOf(el.labels[0]);
    // LinkedIn's newer Easy Apply: <div><input aria-label="<the question>"><label for=id></label></div><div><p>Yes</p></div>
    // (the label is an empty box, the option text sits in the next element, and aria-label is the question)
    if (el.type === "radio" || el.type === "checkbox") {
      const box = el.parentElement;
      const sib = box && box.nextElementSibling;
      if (sib && clean(sib.textContent) && clean(sib.textContent).length < 120) return clean(sib.textContent);
    }
    if (el.getAttribute("aria-label")) return clean(el.getAttribute("aria-label"));
    const next = el.nextSibling;
    if (next && clean(next.textContent)) return clean(next.textContent);
    return textOf(el) || clean(el.value);
  }

  // ---------------------------------------------------------------- collecting fields

  let counter = 0;
  const registry = new Map(); // field id -> { type, els, field }

  let entryCount = new Map();
  function register(type, els, extra) {
    const id = `jf${++counter}`;
    els.forEach((e) => (e.dataset.jfId = id));
    const label = extra.label || "";
    // Dec 4: every fill (not only the repair) tells the answer engine what the page said about the box and whether it takes only numbers:
    // the normal fill re-typed "Immediate" into LinkedIn's numeric Notice Period box 20 times, undoing the fix the repair/vision had typed.
    const el0 = els[0];
    if (el0 && el0.tagName === "INPUT" && !/^(radio|checkbox|file|hidden)$/i.test(el0.type || "")) {   // text-like boxes only
      try {
        const err = errorText(el0);
        if (err) extra = { ...extra, error: err };
      } catch (e) { /* never block a fill */ }
      const im = el0.getAttribute("inputmode") || (/numeric/i.test(el0.id || "") ? "numeric" : "");
      if (im) extra = { ...extra, inputmode: im };
    }
    let q_conf;
    if (type === "radio" || type === "checkbox_group") q_conf = !label ? "none" : chatQuestion(els[0]) || els[0].closest("fieldset,[role=radiogroup],[role=group]") ? "high" : "medium";
    else if (type === "checkbox" || type === "file") q_conf = label ? "high" : "none";
    else q_conf = confOf(lastSrc, label);
    const section = sectionOf(els[0]);
    const ek = `${section.replace(/[\s#\d]+$/, "").toLowerCase()}|${label.toLowerCase().replace(/[^a-z]/g, "").slice(0, 40)}|${type}`;
    const entry = entryCount.get(ek) || 0;
    entryCount.set(ek, entry + 1);
    const field = { id, type, ...extra, q_conf, section, entry };
    registry.set(id, { type, els, field });
    return field;
  }

  function isPlaceholderOption(opt, index) {
    return (index === 0 && (!opt.value || /select|choose|--|please/i.test(opt.textContent))) || !clean(opt.textContent);
  }

  let alreadyFilled = 0; // fields skipped because they already have a value (tick "replace" to refill)
  // What empty custom dropdowns show instead of a value.
  const PLACEHOLDER = /^(select|choose|pick|please (select|choose)|--|—|none selected|start typing|type to search|search)\b|\.\.\.$|…$/i;

  function collect(overwrite) {
    registry.clear();
    alreadyFilled = 0;
    entryCount = new Map();
    rootCache = roots();
    qsa("[data-jf-group]").forEach((n) => delete n.dataset.jfGroup);
    qsa("[data-jf-id]").forEach((n) => delete n.dataset.jfId);   // stale marks made a custom dropdown invisible to every later collect (refill after an error)
    const fields = [];
    const doneGroups = new Set();
    const allControls = qsa("input, textarea, select, [role=radio], [role=checkbox], [role=combobox]:not(input), [aria-haspopup=listbox]:not(input), [contenteditable]:not([contenteditable=false]), [role=textbox]:not(input):not(textarea)");
    // Nov 17: with LinkedIn's Easy Apply dialog open, the page's own Search box (a role=combobox input in the header) was collected as a "field":
    // the fill typed into it and the tab jumped to the search results ("jobs · india"). While a modal is open, only ITS controls count.
    let modal = null;
    for (const d of document.querySelectorAll("dialog[open], [role=dialog], [role=alertdialog], [aria-modal=true], .artdeco-modal, .jobs-easy-apply-modal")) {
      try { if (isVisible(d) && (d.innerText || "").trim().length > 30) modal = d; } catch { /* ignore */ }
    }
    const controls = modal ? allControls.filter((c) => modal.contains(c)) : allControls;

    for (const el of controls) {
      if (el.dataset.jfSkip || outOfScope(el)) continue;
      const tag = el.tagName.toLowerCase();
      const type = (el.getAttribute("type") || "").toLowerCase();
      if (tag === "input" && SKIP_TYPES.has(type)) continue;

      // Native radios: one field per name.
      if (tag === "input" && type === "radio") {
        const key = `radio:${el.form ? [...document.forms].indexOf(el.form) : -1}:${el.name}`;
        if (!el.name || doneGroups.has(key)) continue;
        doneGroups.add(key);
        const els = [...rootOf(el).querySelectorAll(`input[type=radio][name="${CSS.escape(el.name)}"]`)].filter(isUsable)
          // Naukri recruiter questions offer "Skip this question": a mandatory question must never be answered with it ("Your application was not accepted due to incomplete information")
          .filter((e) => !(/(^|\.)naukri\.com$/.test(location.hostname) && /^skip( this question)?$/i.test(optionLabel(e))));
        if (!els.length) continue;
        if (!overwrite && els.some((e) => e.checked)) { alreadyFilled++; continue; }
        fields.push(register("radio", els, { label: groupQuestion(els), options: els.map(optionLabel), required: els.some((e) => e.required) }));
        continue;
      }

      // Native checkboxes: group by name when several share it.
      if (tag === "input" && type === "checkbox") {
        if (!isUsable(el)) continue;
        const same = el.name ? [...rootOf(el).querySelectorAll(`input[type=checkbox][name="${CSS.escape(el.name)}"]`)].filter(isUsable) : [el];
        if (same.length > 1) {
          const key = `cbg:${el.name}`;
          if (doneGroups.has(key)) continue;
          doneGroups.add(key);
          if (!overwrite && same.some((e) => e.checked)) continue;
          fields.push(register("checkbox_group", same, { label: groupQuestion(same), options: same.map(optionLabel) }));
        } else {
          if (!overwrite && el.checked) continue;
          fields.push(register("checkbox", [el], { label: labelFor(el) || optionLabel(el), required: el.required }));
        }
        continue;
      }

      // Custom ARIA radios (divs/buttons) grouped by their radiogroup.
      if (el.getAttribute("role") === "radio") {
        const group = el.closest("[role=radiogroup]") || el.parentElement;
        if (!group || group.dataset.jfGroup) continue;
        group.dataset.jfGroup = "1";
        const els = [...group.querySelectorAll("[role=radio]")].filter(isVisible);
        if (!els.length || (!overwrite && els.some((e) => e.getAttribute("aria-checked") === "true"))) continue;
        fields.push(register("radio", els, { label: groupQuestion(els), options: els.map((e) => textOf(e) || clean(e.getAttribute("aria-label"))) }));
        continue;
      }
      if (el.getAttribute("role") === "checkbox") {
        if (!isVisible(el) || (!overwrite && el.getAttribute("aria-checked") === "true")) continue;
        fields.push(register("checkbox", [el], { label: textOf(el) || nearbyQuestion(el) }));
        continue;
      }

      // Custom dropdowns that aren't inputs: a button / div showing "Select..." that opens a list of options.
      if (tag !== "input" && tag !== "textarea" && tag !== "select" &&
          (el.getAttribute("role") === "combobox" || el.getAttribute("aria-haspopup") === "listbox")) {
        if (!isVisible(el) || (el.parentElement && el.parentElement.closest("[data-jf-id]")) || el.querySelector("input:not([type=hidden])")) continue;
        const shown = clean(textOf(el));
        if (!overwrite && shown && !PLACEHOLDER.test(shown)) { alreadyFilled++; continue; }
        const label = labelFor(el) || nearbyQuestion(el);
        fields.push(register("combobox", [el], { label, hint: hintFor(el), required: isRequired(el, label), custom: true }));
        continue;
      }

      // Rich-text / chat inputs (contenteditable divs, e.g. Naukri's apply questions, cover-letter editors).
      if (tag !== "input" && tag !== "textarea" && tag !== "select" && el.getAttribute("role") !== "combobox") {
        const editable = el.isContentEditable || el.getAttribute("role") === "textbox";
        if (!editable || !isVisible(el)) continue;
        if (el.parentElement && el.parentElement.closest("[contenteditable]:not([contenteditable=false])")) continue; // inner node of an editor
        if (!overwrite && clean(textOf(el))) { alreadyFilled++; continue; }
        const label = labelFor(el);
        // Naukri recruiter chat: long essays were rejected as "incomplete information" (Nov 24; short one-sentence answers were accepted): keep it to ~150 characters
        const chatCap = /(^|\.)naukri\.com$/.test(location.hostname) ? { maxlength: 150 } : {};
        fields.push(register("textarea", [el], { label, hint: hintFor(el), placeholder: clean(el.getAttribute("placeholder") || el.getAttribute("data-placeholder") || ""), required: isRequired(el, label), ...chatCap }));
        continue;
      }
      if (!isUsable(el)) continue;
      const label = labelFor(el);

      if (type === "file") {
        if (!RESUME_LABEL.test(`${label} ${el.name} ${el.id} ${el.accept}`)) continue;
        if (!overwrite && el.files && el.files.length) continue;
        fields.push(register("file", [el], { label }));
        continue;
      }

      if (tag === "select") {
        const opts = [...el.options].filter((o, i) => !isPlaceholderOption(o, i) && !o.disabled);
        if (!opts.length) continue;
        const current = el.selectedIndex > -1 && !isPlaceholderOption(el.options[el.selectedIndex], el.selectedIndex);
        if (!overwrite && current) { alreadyFilled++; continue; }
        fields.push(register(el.multiple ? "checkbox_group" : "select", [el], {
          label, hint: hintFor(el), required: isRequired(el, label), options: opts.map((o) => clean(o.textContent)),
        }));
        continue;
      }

      // Text-like inputs, textareas and searchable dropdowns.
      const value = el.value !== undefined ? el.value : textOf(el);
      if (!overwrite && clean(value) && !PLACEHOLDER.test(clean(value))) { alreadyFilled++; continue; }
      const isCombo = el.getAttribute("role") === "combobox" || el.getAttribute("aria-autocomplete") === "list";
      let ftype = tag === "textarea" ? "textarea" : ["email", "tel", "url", "number", "date", "month"].includes(type) ? type : "text";
      if (isCombo) ftype = "combobox";
      if (ftype === "tel") ftype = "text";
      const field = { label, hint: hintFor(el), placeholder: clean(el.placeholder), required: isRequired(el, label),
                      attr: clean(`${el.name || ""} ${el.id && !/^jf\d+$/.test(el.id) ? el.id : ""}`).slice(0, 80) };
      const ml = parseInt(el.getAttribute("maxlength"), 10);
      if (ml > 0 && ml < 100000) field.maxlength = ml;
      if (isCombo) {
        const listId = el.getAttribute("aria-controls") || el.getAttribute("aria-owns");
        const list = listId && byId(el, listId);
        if (list) field.options = [...list.querySelectorAll("[role=option]")].map(textOf).filter(Boolean).slice(0, 80);
      }
      fields.push(register(ftype, [el], field));
    }
    return fields;
  }

  // ---------------------------------------------------------------- filling

  function setEditableText(el, value) {
    el.focus();
    const sel = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(el);
    sel.removeAllRanges();
    sel.addRange(range);
    // insertText goes through the editor's own input handling (React/Draft/Quill); else plain text.
    let ok = false;
    try {
      ok = document.execCommand("insertText", false, value) && clean(textOf(el)) === clean(value);
    } catch {}
    if (!ok) {
      el.textContent = value;
      el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: value }));
    }
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.dispatchEvent(new Event("blur", { bubbles: true }));
  }

  function setNativeValue(el, value) {
    if (el.isContentEditable || !("value" in el)) return setEditableText(el, value);
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype
      : el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    el.focus();
    if (setter) setter.call(el, value);
    else el.value = value;
    // React, Angular and Vue all listen to these.
    try { el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: String(value) })); }
    catch { el.dispatchEvent(new Event("input", { bubbles: true })); }
    el.dispatchEvent(new Event("change", { bubbles: true }));
    try { el.dispatchEvent(new FocusEvent("focusout", { bubbles: true })); } catch { /* old engines */ }
    el.dispatchEvent(new Event("blur", { bubbles: true }));
    try { el.blur(); } catch { /* not focusable */ }
  }

  // Did the page really keep what we typed? (React inputs often revert a value set without the right events.)
  const sameText = (a, b) => clean(String(a)).toLowerCase().replace(/[\s()\-+]/g, "") === clean(String(b)).toLowerCase().replace(/[\s()\-+]/g, "");
  async function setAndVerify(el, value) {
    setNativeValue(el, value);
    await new Promise((r) => setTimeout(r, 60));
    if (el.isContentEditable || !("value" in el)) return sameText(textOf(el), value) || clean(textOf(el)).length >= Math.min(clean(value).length, 20);  // read back (chat boxes)
    if (sameText(el.value, value) || (el.type === "number" && Number(el.value) === Number(value))) return true;
    // second technique: select the text and let the browser insert it like a user would (fires every native event)
    try {
      el.focus(); el.select && el.select();
      if (document.execCommand("insertText", false, String(value))) await new Promise((r) => setTimeout(r, 60));
    } catch { /* ignore */ }
    if (sameText(el.value, value)) return true;
    // input masks / formatters (phone, dates) rewrite the value: accept when the digits agree
    const digits = (x) => String(x).replace(/\D/g, "");
    return digits(value).length >= 4 && digits(el.value) === digits(value);
  }

  function isChecked(el) {
    return el.type === "radio" || el.type === "checkbox" ? el.checked : el.getAttribute("aria-checked") === "true";
  }

  // Options of THIS dropdown: the list it controls (aria-controls / aria-owns / aria-activedescendant's list), else the rows that appeared
  // after it was opened (`before` = the option nodes visible before opening). Never "every option on the page": an open menu elsewhere or
  // another field's list supplied wrong options before (Nov 24 audit).
  const OPTION_SEL = "[role=option], [role=listbox] li, ul[class*=option] li, [class*=menu] [class*=option]";
  function visibleOptions(el, before) {
    const listId = el.getAttribute("aria-controls") || el.getAttribute("aria-owns");
    const list = listId && byId(el, listId);
    let opts = list ? [...list.querySelectorAll("[role=option], li")] : [];
    if (!opts.length && before) opts = qsa(OPTION_SEL).filter((o) => !before.has(o));
    return opts.filter(isVisible).filter((o) => clean(textOf(o)) && o.getAttribute("aria-disabled") !== "true");
  }
  const optionsBefore = () => new Set(qsa(OPTION_SEL).filter(isVisible));
  // Is the open list complete? (its scroll box hides nothing and aria-setsize does not say there are more rows)
  function listComplete(opts) {
    if (!opts.length) return false;
    const box = opts[0].closest("[role=listbox], ul") || opts[0].parentElement;
    if (box && box.scrollHeight > box.clientHeight + 2) return false;
    const size = +(opts[0].getAttribute("aria-setsize") || 0);
    return !(size && size > opts.length);
  }
  // Strict choice (same rule as the server's choose.match_option): the row equal to the value, else the ONE row holding every word of it.
  const norm = (t) => clean(t).toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "").replace(/[^a-z0-9+#. ]+/g, " ").replace(/\s+/g, " ").trim();
  const words = (t) => norm(t).split(" ").filter((w) => w && !["the", "and", "of", "for", "in", "at", "to", "a", "an", "or"].includes(w));
  function strictPick(opts, value) {
    const v = norm(value);
    const exact = opts.filter((o) => norm(textOf(o)) === v);
    if (exact.length) return exact[0];
    const vw = words(value);
    if (!vw.length) return null;
    const hits = opts.filter((o) => { const ow = new Set(words(textOf(o))); return vw.every((w) => ow.has(w)); });
    if (hits.length === 1) return hits[0];
    if (hits.length > 1) {  // the row with the fewest extra words, only when it is the single best
      const extra = hits.map((o) => words(textOf(o)).length - vw.length);
      const best = Math.min(...extra);
      const top = hits.filter((_, i) => extra[i] === best);
      return top.length === 1 ? top[0] : null;
    }
    return null;
  }
  // What the control shows now (its own text / value, without the open list inside its wrapper)
  function shownValue(el) {
    if ("value" in el && el.tagName !== "BUTTON") return clean(el.value);
    const c = el.cloneNode(true);
    c.querySelectorAll("[role=listbox], ul, [aria-live], [role=status]").forEach((x) => x.remove());
    return clean(c.textContent);
  }

  function openDropdown(el) {
    el.focus();
    for (const type of ["pointerdown", "mousedown", "mouseup", "click"]) {
      el.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, view: window }));
    }
    el.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, key: "ArrowDown", code: "ArrowDown" }));
  }

  function closeDropdown(el) {
    // Escape bubbles up: inside LinkedIn's Easy Apply <dialog> it CLOSES the whole application ("Save this application?").
    // So only a custom dropdown that is really open gets it, never a native <select> or a closed combobox.
    if (el.tagName !== "SELECT" && el.getAttribute("aria-expanded") === "true") {
      el.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, key: "Escape", code: "Escape" }));
    }
    if (document.activeElement === el) el.blur();
  }

  async function readDropdownOptions(el) {
    const before = optionsBefore();
    openDropdown(el);
    let opts = [];
    for (let i = 0; i < 6 && !opts.length; i++) {
      await sleep(120);
      opts = visibleOptions(el, before);
    }
    const texts = [...new Set(opts.map((o) => clean(textOf(o))))].filter((t) => t && !PLACEHOLDER.test(t)).slice(0, 150);
    const complete = texts.length < 150 && listComplete(opts);
    closeDropdown(el);
    await sleep(80);
    return { texts, complete };
  }

  // A human's way with a dropdown: open it and look; if the row is not visible (a long list), TYPE the first letters of the answer and look
  // again; click only the row that means the answer; then check the control really shows it. No row means it = false (never a neighbour).
  async function chooseComboOption(el, value) {
    const isInput = el.tagName === "INPUT" || el.tagName === "TEXTAREA";
    const queries = [value, ...words(value).filter((w) => w.length >= 4).sort((a, b) => b.length - a.length).slice(0, 2), clean(value).slice(0, 3)]
      .filter((q, i, a) => q && a.findIndex((x) => norm(x) === norm(q)) === i);
    for (let attempt = 0; attempt < (isInput ? queries.length : 2); attempt++) {
      const before = optionsBefore();
      if (isInput) setNativeValue(el, queries[attempt]);   // search boxes: type to filter (full answer, then its distinctive word, then its first letters)
      openDropdown(el);
      if (!isInput && attempt === 1) {   // a fixed list: typing letters jumps to the row that starts with them
        for (const ch of clean(value).slice(0, 4)) el.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, key: ch }));
      }
      for (let i = 0; i < 8; i++) {
        await sleep(150);
        const opts = visibleOptions(el, before);
        if (!opts.length) continue;
        let pick = strictPick(opts, value);
        // "Where do you live" type-aheads (LinkedIn "Location (city)": typing "Pune" lists "Pune District, Maharashtra, India", "Pune City, ...",
        // "Pune/Pimpri-Chinchwad Area"...; the strict picker refused them all, the required field stayed empty and the job looped until "too
        // many steps"). Only for city / location questions: a real place that STARTS with your city (a "City" row first, never an "Area").
        if (!pick && /\b(city|location|current location|town|where do you live)\b/i.test(labelFor(el))) {
          const city = norm(String(value).split(",")[0]);
          const places = opts.filter((o) => norm(textOf(o)).startsWith(city) && /,/.test(textOf(o)) && !/\barea\b/i.test(textOf(o)));
          pick = places.find((o) => /\bcity\b/i.test(textOf(o))) || places[0] || null;
        }
        if (pick) {
          const want = clean(textOf(pick));
          pick.scrollIntoView({ block: "nearest" });
          for (const type of ["pointerdown", "mousedown", "mouseup", "click"]) {
            pick.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, view: window }));
          }
          await sleep(200);
          const shown = shownValue(el);
          // read back: the control shows the chosen row (or, for search boxes that keep no text, the list closed)
          if (shown ? words(want).every((w) => new Set(words(shown)).has(w)) || norm(shown) === norm(want) : !visibleOptions(el, before).length) return true;
          return false;
        }
        break;
      }
      closeDropdown(el);
    }
    return false;
  }

  async function attachResume(el) {
    const file = await send({ type: "jf-resume" });
    const bytes = Uint8Array.from(atob(file.base64), (c) => c.charCodeAt(0));
    const dt = new DataTransfer();
    dt.items.add(new File([bytes], file.name, { type: file.type }));
    el.files = dt.files;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    // Evidence for the app's log: which file, and whether the form really holds / shows it a moment later
    setTimeout(() => {
      const shown = (el.isConnected && el.files && el.files.length > 0) || (document.body.innerText || "").includes(file.name.replace(/\.pdf$/i, ""));
      send({ type: "jf-resume-done", tailored: !!file.tailored, shown, host: location.hostname }).catch(() => {});
    }, 2500);
  }

  function mark(entry, ok, note) {
    const target = entry.els.length > 1 ? entry.els[0].closest("fieldset,[role=radiogroup]") || entry.els[0].parentElement : entry.els[0];
    const box = target && (target.type === "radio" || target.type === "checkbox") && target.labels?.[0] ? target.labels[0] : target;
    if (!box) return;
    box.style.outline = ok ? FILLED : REVIEW;
    box.style.outlineOffset = "2px";
    box.title = ok ? "Filled by FresherPilot: please check" : `FresherPilot: needs your answer${note ? ` (${note})` : ""}`;
  }

  async function apply(entry, value) {
    const { type, els } = entry;
    if (type === "select" || (type === "checkbox_group" && els[0].tagName === "SELECT")) {
      const sel = els[0];
      const wanted = value.split(" || ").map((v) => v.trim().toLowerCase());
      let any = false;
      [...sel.options].forEach((o) => {
        if (wanted.includes(clean(o.textContent).toLowerCase())) {
          if (sel.multiple) o.selected = true;
          else {
            // React / Vue forms only notice a value set through the element's own setter
            const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
            if (setter) setter.call(sel, o.value);
            else sel.value = o.value;
          }
          any = true;
        }
      });
      if (any) {
        sel.dispatchEvent(new Event("input", { bubbles: true }));
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        await new Promise((r) => setTimeout(r, 40));
        if (!sel.multiple) return wanted.includes(clean(sel.selectedOptions[0]?.textContent || "").toLowerCase());
      }
      return any;
    }
    if (type === "radio" || type === "checkbox_group") {
      const wanted = value.split(" || ").map((v) => v.trim().toLowerCase());
      let any = false;
      for (const el of els) {
        const text = (el.getAttribute("role") ? textOf(el) || el.getAttribute("aria-label") : optionLabel(el)).toLowerCase();
        if (wanted.includes(clean(text)) && !isChecked(el)) {
          el.click();
          await new Promise((r) => setTimeout(r, 60));
          if (!isChecked(el)) {   // styled radios: the click lands on the label
            const lab = el.labels && el.labels[0];
            if (lab) { lab.click(); await new Promise((r) => setTimeout(r, 60)); }
          }
          any = isChecked(el) || any;   // read back: counted only when the option really is selected
        } else if (wanted.includes(clean(text))) any = true;
      }
      return any;
    }
    if (type === "checkbox") {
      const want = value === "true";
      if (isChecked(els[0]) !== want) {
        els[0].click();
        await new Promise((r) => setTimeout(r, 50));
        if (isChecked(els[0]) !== want) { const lab = els[0].labels && els[0].labels[0]; if (lab) lab.click(); await new Promise((r) => setTimeout(r, 50)); }
      }
      return isChecked(els[0]) === want;
    }
    if (type === "combobox") return chooseComboOption(els[0], value);
    return setAndVerify(els[0], value);
  }

  function toast(text) {
    if (window.top !== window) return;
    const box = document.createElement("div");
    box.textContent = text;
    Object.assign(box.style, {
      position: "fixed", right: "16px", bottom: "16px", zIndex: 2147483647, maxWidth: "360px",
      background: "#15202b", color: "#fff", padding: "12px 14px", borderRadius: "10px",
      font: "14px/1.4 system-ui, sans-serif", boxShadow: "0 6px 24px rgba(0,0,0,.25)",
    });
    document.body.appendChild(box);
    setTimeout(() => box.remove(), 9000);
  }

  // ---------------------------------------------------------------- entry point

  // VALIDATION REPAIR (replaces the old "never stop" ForceFill, which typed today's date into any date box, the first option of any list and
  // 0/1/2/3 into any number box WITHOUT reading the question: Nov 24 audit). Now: only fields the page itself marks invalid / shows an error
  // for are asked again, WITH the page's error text, through the same answer engine. No answer = left for the owner.
  // LinkedIn Easy Apply: a recruiter's question may be a NUMBER box even when it reads like yes/no ("Do you have working experience in RAG
  // pipeline?"); its only error is "Invalid input" (Nov 26: "Yes, 8 months" and "Yes" refused, "1" and "0.7" accepted). Say so to the answer engine.
  function errorText(el) {
    const t = errorTextRaw(el);
    if (t && /linkedin\.com$/.test(location.hostname) && /invalid input/i.test(t) && el.tagName === "INPUT" && !/^\s*[\d.]+\s*$/.test(el.value || ""))
      return t + " (LinkedIn: this box accepts ONLY A NUMBER: answer with the number of years, decimals allowed, e.g. 0.7 for 8 months; 0 if none)";
    return t;
  }
  function errorTextRaw(el) {
    const ids = el.getAttribute("aria-describedby") || el.getAttribute("aria-errormessage");
    if (ids) {
      const t = clean(ids.split(/\s+/).map((id) => textOf(byId(el, id))).join(" "));
      if (t && /invalid|enter|must|required|please|between|larger|smaller|format|select|choose/i.test(t)) return t.slice(0, 160);
    }
    let node = el;
    for (let lvl = 0; lvl < 3 && node && node.parentElement; lvl++, node = node.parentElement) {
      const e = node.parentElement.querySelector('[role=alert], [class*="error" i], [class*="invalid" i], [class*="feedback" i]');
      if (e && isVisible(e) && !e.contains(el) && clean(e.innerText).length > 2 && clean(e.innerText).length < 200) return clean(e.innerText);
    }
    return el.getAttribute("aria-invalid") === "true" ? "invalid value" : "";
  }
  window.__jfRepair = async () => {
    const fields = collect(true).filter((f) => {
      const el = registry.get(f.id).els[0];
      const err = errorText(el);
      if (err) f.error = err;
      return !!err && f.type !== "file";
    });
    if (!fields.length) return 0;
    let res;
    try {
      res = await send({ type: "jf-autofill", payload: { url: location.href, title: `${document.title} | ${textOf(qsa("h1")[0])}`.slice(0, 300),
                                                         page_text: textOf(document.body).slice(0, 12000), fields, repair: true } });
    } catch { return 0; }
    let n = 0;
    for (const a of res.answers || []) {
      const entry = registry.get(a.id);
      if (!entry || !a.value || a.needs_review) continue;
      try { if (await apply(entry, a.value)) { n++; mark(entry, true); } } catch { /* left for the owner */ }
    }
    return n;
  };

  window.__jobFinderFill = async (overwrite) => {
    const summary = { found: 0, filled: 0, review: 0, files: 0, already: 0, job: null, error: null, missing_profile: [], left: [] };
    try {
      // Job SEARCH / listing pages have filter boxes, not an application: never type into them (Nov 12: Naukri's
      // search filters were "filled" with profile data).
      if (/naukri\.com\/[^?#]*-jobs(-in-[^?#/]*)?\/?(\?|#|$)|linkedin\.com\/jobs\/(search|collections)|indeed\.com\/(jobs|q-)|wellfound\.com\/(role|jobs)\/?(\?|$)|internshala\.com\/jobs\/?$/i.test(location.href)) return summary;
      let fields = collect(overwrite);
      // Forms that are still loading (single-page apps, popups): wait up to ~5 s, in the main page or
      // in a frame that has form controls.
      const looksLikeForm = () => window.top === window || qsa("form, input, textarea, select, [contenteditable]").length > 0;
      for (let i = 0; !fields.length && !alreadyFilled && i < 10 && looksLikeForm(); i++) {
        await sleep(500);
        fields = collect(overwrite);
      }
      summary.found = fields.length;
      summary.already = alreadyFilled;
      if (!fields.length) return summary;

      for (const f of fields.filter((x) => x.type === "combobox" && !(x.options && x.options.length)).slice(0, 25)) {
        try {
          const r = await readDropdownOptions(registry.get(f.id).els[0]);
          if (r.texts.length) { f.options = r.texts; f.options_complete = r.complete; }
        } catch {}
      }
      const askFields = fields.filter((f) => f.type !== "file");
      // Ask for the answers first; the resume uploads while the AI is working.
      const answersPromise = askFields.length
        ? send({
            type: "jf-autofill",
            payload: { url: location.href, title: `${document.title} | ${textOf(qsa("h1")[0])}`.slice(0, 300),
                       page_text: textOf(document.body).slice(0, 12000), fields: askFields },
          })
        : Promise.resolve(null);
      answersPromise.catch(() => {});

      const fileFields = fields.filter((f) => f.type === "file");
      await Promise.all(fileFields.map(async (f) => {
        try {
          await attachResume(registry.get(f.id).els[0]);
          summary.files++;
          mark(registry.get(f.id), true);
        } catch (e) {
          mark(registry.get(f.id), false, "attach your resume");
          summary.review++;
        }
      }));

      if (!askFields.length) return summary;
      const res = await answersPromise;
      summary.job = res.job;
      summary.missing_profile = res.missing_profile || [];
      window.__jfLinks = res.links || window.__jfLinks || {};
      for (const a of res.answers || []) {
        const entry = registry.get(a.id);
        if (!entry) continue;
        let ok = false;
        // Nov 14: an email address / phone number must never land in an essay box ("Why should we hire you?"), nor an essay in an email box
        const v = String(a.value || "").trim();
        const looksEmail = /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v), looksPhone = /^[+\d][\d\s\-()]{7,}$/.test(v);
        const wrongPlace = (entry.type === "textarea" && (looksEmail || looksPhone)) || (entry.type === "email" && !looksEmail);
        if (a.value && wrongPlace) { a.value = ""; a.needs_review = true; }
        if (a.value) {
          try {
            ok = await apply(entry, a.value);
          } catch (e) {
            ok = false;
          }
          // typeahead dropdown that does not list "India" but "IN" / "+91": try the other wordings of the same answer
          for (const alt of ok ? [] : (a.alts || [])) {
            try { if (await apply(entry, alt)) { ok = true; break; } } catch {}
          }
        }
        if (ok && !a.needs_review) summary.filled++;
        else {
          summary.review++;
          if (entry.field.required) summary.left.push((entry.field.label || "a question without a readable label").slice(0, 90));
        }
        mark(entry, ok && !a.needs_review, a.value ? "please check this answer" : "no answer in your profile");
      }
      toast(`FresherPilot filled ${summary.filled + summary.files} field(s). ${summary.review} need your review (orange outline). Nothing was submitted.`);
    } catch (e) {
      summary.error = String(e.message || e);
    }
    return summary;
  };
})();
