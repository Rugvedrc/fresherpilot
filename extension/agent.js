// Auto-apply helpers injected into the job tab: readiness detection, challenge detection,
// Vimium-style hints, clicking, and a small status panel with Continue / Skip / Stop.
(() => {
  if (window.__jfAgent) return;

  const visible = (e) => {
    const r = e.getBoundingClientRect();
    const s = getComputedStyle(e);
    return r.width > 2 && r.height > 2 && s.visibility !== "hidden" && s.display !== "none" && s.opacity !== "0" && r.bottom > 0 && r.top < innerHeight * 1.6 && !e.disabled;
  };
  // Rendered and usable anywhere on the page (not just on screen), so a Submit far below is still found.
  const rendered = (e) => {
    const r = e.getBoundingClientRect();
    const s = getComputedStyle(e);
    return r.width > 2 && r.height > 2 && s.visibility !== "hidden" && s.display !== "none" && s.opacity !== "0" && !e.disabled;
  };
  const clean = (t) => String(t || "").replace(/\s+/g, " ").trim();
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // ---------------------------------------------------------------- readiness

  // Page changes and network activity, recorded continuously.
  let lastMutation = performance.now();
  new MutationObserver((records) => {
    // Ignore our own hint badges / status panel.
    if (records.every((r) => [...r.addedNodes, ...r.removedNodes].every((n) => n.classList?.contains("__jfhint") || n.id === "__jf_status"))) return;
    lastMutation = performance.now();
  }).observe(document.documentElement, { childList: true, subtree: true, attributes: true, characterData: true });
  let lastRequest = performance.now();
  try {
    new PerformanceObserver(() => (lastRequest = performance.now())).observe({ type: "resource", buffered: false });
  } catch {}

  const BUSY_TEXT = /^(loading|please wait|just a moment|submitting|processing|uploading)\b|checking your browser|loading\.\.\.|loading…|preparing (your |the )?review|preparing your application/i;

  // Why the page is still busy, or "" when it looks ready.
  function busyReason() {
    if (document.readyState !== "complete") return "page loading";
    if (blockedState() === "challenge-loading") return "security check running";
    if ([...document.querySelectorAll('[aria-busy="true"]')].some(visible)) return "page says it is busy";
    // Step indicators ("step 4 of 4", 100%) are determinate and static: not loading. Only an
    // indeterminate bar (no value) means "wait"; a moving bar also keeps the DOM changing.
    const indeterminate = [...document.querySelectorAll("[role=progressbar], progress")].find(
      (e) => visible(e) && (e.tagName === "PROGRESS" ? !e.hasAttribute("value") : !e.hasAttribute("aria-valuenow"))
    );
    if (indeterminate) return "loading bar";
    // A spinner/skeleton only counts while it is actually animating.
    const animating = (e) => {
      try {
        return e.getAnimations({ subtree: true }).some((a) => a.playState === "running");
      } catch {
        return getComputedStyle(e).animationName !== "none";
      }
    };
    const spinner = [...document.querySelectorAll('[class*="spinner" i], [class*="loader" i], [class*="loading" i], [class*="skeleton" i], [class*="shimmer" i]')]
      .find((e) => visible(e) && e.getBoundingClientRect().width < innerWidth * 0.9 && animating(e));
    if (spinner) return "spinner";
    const dialog = currentDialog();
    const text = clean((dialog || document.body).innerText).slice(0, 400);
    if (BUSY_TEXT.test(text)) return "loading text";
    return "";
  }

  // Wait until the page is loaded, nothing is spinning, and the DOM + network have been quiet a moment.
  async function waitReady(timeout = 30000, quietMs = 800) {
    const start = performance.now();
    let reason = "";
    while (performance.now() - start < timeout) {
      reason = busyReason();
      const now = performance.now();
      if (!reason && now - lastMutation > quietMs && now - lastRequest > 500) return { ready: true, waited: Math.round(now - start) };
      await sleep(200);
    }
    return { ready: false, waited: Math.round(performance.now() - start), reason: reason || "page kept changing" };
  }

  // ---------------------------------------------------------------- security checks / login

  // "challenge" = a human must act, "challenge-loading" = an automatic check still running, "login", or "".
  function blockedState() {
    const frames = [...document.querySelectorAll("iframe")].filter(visible);
    const challengeFrame = frames.find((f) => /challenges\.cloudflare\.com|hcaptcha\.com|recaptcha\/api2\/(bframe|anchor)|arkoselabs|funcaptcha/i.test(f.src || "") && f.getBoundingClientRect().width > 60);
    const text = clean(document.body ? document.body.innerText : "").slice(0, 2000);
    if (/just a moment|checking your browser|checking if the site connection is secure/i.test(document.title + " " + text) && !challengeFrame) return "challenge-loading";
    if (challengeFrame || /verify you are (a )?human|are you a robot|press (&|and) hold|complete the security check/i.test(text)) return "challenge";
    if (/\/(login|signin|sign-in|authwall)\b|nlogin|secure\.indeed\.com\/auth|accounts\.google/i.test(location.href)) return "login";
    return "";
  }

  // ---------------------------------------------------------------- hints

  function currentDialog() {
    // A real dialog element first (LinkedIn's Easy Apply is a <dialog>): a looser "modal"-named element inside it
    // must not be taken for the dialog, or the footer's Next / Submit buttons count as outside it.
    // (an empty wrapper, e.g. Wellfound's, is skipped: the form lives in a sibling modal found below)
    // (opacity is ignored: in a background tab the fade-in never finishes and LinkedIn's dialog stays at opacity 0)
    const boxed = (e) => { const r = e.getBoundingClientRect(), s = getComputedStyle(e); return r.width > 2 && r.height > 2 && s.visibility !== "hidden" && s.display !== "none" && r.bottom > 0 && r.top < innerHeight * 1.6; };
    const real = [...document.querySelectorAll("dialog[open],[role=dialog],[aria-modal=true],[data-testid=dialog]")].filter((e) => boxed(e) && clean(e.innerText).length > 0);
    if (real.length) return real[real.length - 1];
    const dialogs = [...document.querySelectorAll(".artdeco-modal,[class*=modal],[class*=Drawer]")].filter(visible);
    return dialogs[dialogs.length - 1] || null;
  }

  function snapshot() {
    document.querySelectorAll(".__jfhint").forEach((n) => n.remove());
    document.querySelectorAll("[data-jf-hint]").forEach((n) => n.removeAttribute("data-jf-hint"));
    const sel = "a[href],button,[role=button],[role=link],input[type=submit],input[type=button],[role=menuitem],[role=tab],[role=radio],[role=option],summary,label.ssrc__label,div.sendMsg";
    // buttons built from div/span (Indeed's review page, many ATS): include them when their own text is a Submit/Next-style word
    const STEP_WORD = /^(submit( (your|my|the))?( application)?|review( (your|my))?( application)?|next|continue( to (next step|review|application))?|apply( now)?|send( application)?|done|finish|confirm|save and continue)$/i;   // Indeed's review page says "Submit your application" (7 runs ended 'no visible submit button')
    const extra = [...document.querySelectorAll("div[class*=btn i],span[class*=btn i],div[class*=button i],span[class*=button i],div[tabindex='0'],span[tabindex='0'],[onclick]")]
      .filter((e) => !e.matches(sel) && STEP_WORD.test(clean(e.innerText)) && !e.querySelector("button,a[href]"));
    const all = [...document.querySelectorAll(sel), ...extra].filter((e) => rendered(e) && !e.closest("#__jf_status"));
    const dialog = currentDialog();
    // Real buttons (Next / Submit...) first, then links; dialog contents before the rest of the page.
    const isButton = (e) => e.tagName !== "A";
    const order = (list) => list.filter(isButton).concat(list.filter((e) => !isButton(e)));
    const pool = dialog ? order(all.filter((e) => dialog.contains(e))).concat(order(all.filter((e) => !dialog.contains(e))).slice(0, 90)) : order(all);
    const letters = "asdfghjklqwertyuiopzxcvbnm";
    const items = [];
    pool.slice(0, 320).forEach((e, i) => {
      const key = letters[Math.floor(i / 26) % 26] + letters[i % 26];
      e.setAttribute("data-jf-hint", key);
      const r = e.getBoundingClientRect();
      const b = document.createElement("div");
      b.className = "__jfhint";
      b.textContent = key;
      Object.assign(b.style, {
        position: "fixed", left: `${Math.max(0, r.left)}px`, top: `${Math.max(0, r.top)}px`, background: "#fde047",
        color: "#000", font: "bold 11px monospace", padding: "0 3px", zIndex: 2147483646, borderRadius: "3px", pointerEvents: "none",
      });
      document.body.appendChild(b);
      items.push({
        key, text: clean(e.innerText || e.value).slice(0, 80), label: clean(e.getAttribute("aria-label")).slice(0, 80),
        tag: e.tagName.toLowerCase(), href: (e.getAttribute("href") || "").slice(0, 100), in_dialog: !!(dialog && dialog.contains(e)),
        below: r.top > innerHeight, // further down the page (clicking scrolls to it)
      });
    });
    const root = dialog || document.body;
    const fields = [...root.querySelectorAll("input:not([type=hidden]):not([type=submit]):not([type=button]),select,textarea,[contenteditable]:not([contenteditable=false]),[role=textbox]:not(input):not(textarea)")].filter((f) => (rendered(f) || ((f.type === "radio" || f.type === "checkbox") && f.labels && [...f.labels].some(rendered))) && !f.closest("#__jf_status"));  // LinkedIn hides the radio input itself, only its label shows
    const empty = fields.filter((f) => (f.type === "radio" || f.type === "checkbox" ? false : !clean(f.value !== undefined ? f.value : f.innerText))).length;
    // "Applied" shown as a plain span/div (Naukri, LinkedIn "Applied 2d ago"), not a button the list above would hold.
    const already = !dialog && [...document.querySelectorAll("button,div,span,a,p")].some((e) => {
      if (e.childElementCount > 1 || e.closest("#__jf_status, nav, aside, header, footer, [role=navigation], a[href]")) return false;  // a nav link "Applied" is not this job's state
      const t = clean(e.innerText);
      return t.length > 0 && t.length < 24 && /^(?:✓\s*)?(?:already\s+)?applied(?:\s*✓)?(?:\s+\d+\s*\w+\s+ago)?$/i.test(t) && e.getBoundingClientRect().width > 2 && e.getBoundingClientRect().height > 2 && e.getBoundingClientRect().top < innerHeight * 1.2;  // a DISABLED "Applied" button counts too
    });
    return {
      already, url: location.href, title: document.title, items, dialog: !!dialog, fields: fields.length, empty_fields: empty,
      empty_required: emptyRequired(), busy: busyReason(),
      blocked: blockedState(), text: clean(root.innerText).slice(0, 2500), full_text: clean(document.body.innerText).slice(0, 8000),
    };
  }

  function click(key) {
    const el = document.querySelector(`[data-jf-hint="${key}"]`);
    if (!el) return false;
    el.scrollIntoView({ block: "center" });
    document.querySelectorAll(".__jfhint").forEach((n) => n.remove());
    if (el.tagName === "A" && el.target === "_blank") el.removeAttribute("target"); // keep the flow in this tab
    el.click();
    lastMutation = performance.now();
    return true;
  }

  // The QUESTION of a control in words (never its name/id): label, aria, legend, or the newest bot message of a chat drawer.
  function questionOf(el) {
    const chat = el.closest('[class*="chatbot" i], [class*="chat-bot" i], [id*="chatbot" i]');
    if (chat) {
      const m = [...chat.querySelectorAll('[class*="botMsg" i], [class*="bot-msg" i], [class*="botItem" i], [class*="bot_msg" i]')].filter((x) => clean(x.innerText).length > 3).pop();
      if (m) return clean(m.innerText).slice(0, 90);
    }
    const ids = el.getAttribute("aria-labelledby");
    const byIds = ids ? clean(ids.split(/\s+/).map((i) => (document.getElementById(i) || {}).innerText || "").join(" ")) : "";
    const fs = el.closest("fieldset"), lg = fs && fs.querySelector("legend");
    return (byIds || clean(el.getAttribute("aria-label")) || clean(el.labels && el.labels[0] && el.labels[0].innerText) || clean(lg && lg.innerText) ||
            clean(el.placeholder) || "a question without a readable label").slice(0, 90);
  }

  // Required questions still unanswered in the open form / drawer. Also chat drawers (Naukri's recruiter questions): an empty answer box or a
  // radio group with nothing chosen there IS a required, unsent answer, whatever the markup says. Contenteditable boxes count too.
  function emptyRequired() {
    const root = currentDialog() || document;
    const out = [];
    const shown = (n) => n && n.getClientRects().length > 0 && getComputedStyle(n).visibility !== "hidden";
    const inChat = (el) => !!el.closest('[class*="chatbot" i], [class*="chat-bot" i], [id*="chatbot" i]');
    const doneGroups = new Set();
    root.querySelectorAll("input, select, textarea, [contenteditable]:not([contenteditable=false]), [role=textbox]:not(input):not(textarea)").forEach((el) => {
      if (el.closest("#__jf_status")) return;
      const req = el.required || el.getAttribute("aria-required") === "true" || inChat(el);
      if (!req || el.disabled || el.type === "hidden" || el.type === "file" || el.type === "submit" || el.type === "button") return;
      if (!shown(el) && !(el.labels && [...el.labels].some(shown))) return;
      if (el.type === "radio") {
        const key = el.name || questionOf(el);
        if (doneGroups.has(key)) return;
        doneGroups.add(key);
        const group = el.name ? root.querySelectorAll(`input[type=radio][name="${CSS.escape(el.name)}"]`) : [el];
        if (![...group].some((r) => r.checked)) out.push(questionOf(el));
      } else if (el.type === "checkbox") {
        if (!inChat(el) && !el.checked) out.push((el.labels && el.labels[0] && clean(el.labels[0].innerText)) || questionOf(el));
      } else if (!clean(el.isContentEditable || el.getAttribute("role") === "textbox" ? el.innerText : el.value)) {
        out.push(questionOf(el));
      }
    });
    // Custom widgets (Google Forms dropdowns / radio + checkbox groups are divs): required and nothing chosen. Nov 26: a Google Form
    // looped fill -> Submit -> "This is a required question" 15 times because these were invisible to this check.
    root.querySelectorAll('[role=listbox][aria-required=true], [role=radiogroup][aria-required=true], [role=group][aria-required=true], [role=combobox][aria-required=true]').forEach((w) => {
      if (!shown(w) || w.closest("#__jf_status")) return;
      // Native controls inside the widget count too: Indeed wraps plain <input type=radio> in role=radiogroup aria-required, and a checked
      // native radio has no aria-checked (Nov 27: Genpact/Capco were parked 10 min each with every question answered).
      const chosen = w.querySelector('[aria-selected=true]:not([data-value=""]), [aria-checked=true], input[type=radio]:checked, input[type=checkbox]:checked') ||
        [...w.querySelectorAll("select, input:not([type=radio]):not([type=checkbox]):not([type=hidden]), textarea")].some((c) => clean(c.value)) ||
        (w.getAttribute("role") === "combobox" && clean(w.value || w.innerText) && !/^(choose|select)\b/i.test(clean(w.innerText)));
      if (!chosen) out.push(questionOf(w) || clean(w.getAttribute("aria-label") || "") || "a required choice");
    });
    // The page itself says something is missing ("This is a required question", "This field is required"): believe the page.
    root.querySelectorAll('[role=alert], [aria-live], [class*="error" i], [id*="error" i]').forEach((e) => {
      const t = clean(e.innerText);
      if (!t || t.length > 120 || !shown(e) || e.closest("#__jf_status")) return;
      if (!/this is a required question|this (field|question) is required|required field|please (fill|select|choose|answer)/i.test(t)) return;
      const q = e.closest('[role=listitem], fieldset, [class*="question" i], [class*="field" i]');
      const head = q && (q.querySelector('[role=heading], legend, label') || q);
      out.push(clean(head ? head.innerText : t).split(/\*|\n/)[0].slice(0, 120) || t);
    });
    return [...new Set(out)];
  }

  // ---------------------------------------------------------------- status panel (in the job tab)

  function showStatus(text, waiting) {
    let host = document.getElementById("__jf_status");
    if (!host) {
      host = document.createElement("div");
      host.id = "__jf_status";
      Object.assign(host.style, { position: "fixed", right: "16px", bottom: "16px", zIndex: 2147483647 });
      host.attachShadow({ mode: "open" });
      document.documentElement.appendChild(host);
    }
    const esc = (s) => String(s || "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
    const accent = waiting ? "#f2b246" : "#6ea0ff";
    const min = host.dataset.min === "1";
    host.shadowRoot.innerHTML = `
      <style>
        *{box-sizing:border-box}
        .box{font:13.5px/1.45 system-ui,"Segoe UI",sans-serif;background:#151820;color:#eef0f4;border:1px solid #2a3040;border-radius:${min ? "999px" : "18px"};
             width:${min ? "auto" : "300px"};box-shadow:0 14px 40px rgba(0,0,0,.5);overflow:hidden}
        .hd{display:flex;align-items:center;gap:9px;padding:${min ? "8px 8px 8px 14px" : "12px 10px 4px 14px"}}
        .dot{width:9px;height:9px;border-radius:50%;background:${accent};animation:p 1.6s infinite;flex:none}
        @keyframes p{50%{opacity:.4}}
        .name{font-weight:700;letter-spacing:-.01em}
        .sp{flex:1}
        .min{border:0;background:none;color:#8a90a0;cursor:pointer;font:700 16px/1 inherit;padding:3px 8px;border-radius:8px}
        .min:hover{background:#232838;color:#fff}
        .bd{padding:2px 14px 14px;display:${min ? "none" : "grid"};gap:12px}
        .msg{color:#c9cfdb;word-break:break-word;font-size:14px}
        .row{display:flex;gap:6px;flex-wrap:wrap}
        button.a{font:inherit;font-weight:600;font-size:13px;border:1px solid #3a4153;border-radius:999px;padding:6px 14px;cursor:pointer;background:#1d2230;color:#eef0f4}
        button.a:hover{border-color:#8a90a0}
        button.go{background:#eef0f4;border-color:#eef0f4;color:#0d0f13}
        button.stop{color:#ff6b75;border-color:#4a2a30;background:transparent}
        button:focus-visible{outline:2px solid #6ea0ff;outline-offset:2px}
      </style>
      <div class="box" role="status" aria-live="polite">
        <div class="hd"><span class="dot"></span><span class="name">${min ? esc(String(text || "FresherPilot").slice(0, 38)) : waiting ? "FresherPilot needs you" : "FresherPilot is applying"}</span><span class="sp"></span>
          <button class="min" data-a="min" aria-label="${min ? "Expand" : "Minimize"}">${min ? "+" : "-"}</button></div>
        <div class="bd"><div class="msg">${esc(text)}</div>
          <div class="row">${waiting ? '<button class="a go" data-a="continue">Continue</button><button class="a" data-a="skip">Skip job</button>' : ""}<button class="a stop" data-a="stop">Stop</button></div></div>
      </div>`;
    host.shadowRoot.querySelectorAll("button").forEach((b) =>
      b.addEventListener("click", () => {
        if (b.dataset.a === "min") { host.dataset.min = host.dataset.min === "1" ? "0" : "1"; showStatus(text, waiting); return; }
        chrome.runtime.sendMessage({ type: "jf-command", action: b.dataset.a });
        showStatus(b.dataset.a === "continue" ? "Continuing…" : b.dataset.a === "skip" ? "Skipping this job…" : "Stopping…", false);
      })
    );
  }

  // Scroll down the page and back so content that only appears when scrolled into view
  // (lazy-loaded Apply buttons, e.g. on Indeed) is created before the page is read.
  async function scrollThrough() {
    const scroller = currentDialog() || document.scrollingElement || document.documentElement;
    const startY = scroller.scrollTop;
    for (let i = 0; i < 12; i++) {
      const before = scroller.scrollTop;
      scroller.scrollBy({ top: Math.max(400, innerHeight * 0.8), behavior: "instant" });
      await sleep(250);
      if (scroller.scrollTop === before) break; // reached the bottom
    }
    await sleep(400);
    scroller.scrollTo({ top: startY, behavior: "instant" });
    await sleep(200);
    return true;
  }

  // ---- EYES (vision rescue, Nov 26): numbered red boxes on every visible clickable / fillable element (an open dialog's
  // elements first), screenshot taken by background.js, the vision model answers with a box number, boxAct acts on it.
  function markBoxes(maxN = 70, focusFirstProblem = true) {
    clearBoxes(true);
    // our own status panel must not be in the screenshot (Nov 26: vision read "Answer: ..." in it as the page's question)
    const panel = document.getElementById("__jf_status");
    if (panel) { panel.dataset.vxHidden = panel.style.display || "-"; panel.style.display = "none"; }
    if (focusFirstProblem) {   // bring the problem into view: the first field with an error / still-empty required field
      const bad = document.querySelector('[aria-invalid="true"], .error input, .has-error input, [class*="error" i] input') ||
        [...document.querySelectorAll("input[required], select[required], textarea[required], [aria-required=true]")].find((e) => !e.value);
      if (bad) bad.scrollIntoView({ block: "center" });
    }
    const sel = 'input:not([type=hidden]),select,textarea,button,a[href],[role=button],[role=option],[role=combobox],[role=checkbox],[role=radio],' +
                '[role=menuitem],[role=tab],[role=switch],[role=listbox] li,[contenteditable=true],[onclick],label';
    const dlg = currentDialog();
    const pool = [...(dlg ? dlg.querySelectorAll(sel) : []), ...document.querySelectorAll(sel)];
    const vw = innerWidth, vh = innerHeight, out = [], seen = new Set();
    for (const el of pool) {
      if (out.length >= maxN) break;
      if (seen.has(el) || el.closest("[data-vx]") || el.closest("#__jf_status")) continue;
      seen.add(el);
      if (el.tagName === "LABEL" && el.querySelector(sel.replace(/,label$/, ""))) continue;   // the control inside gets the box
      const r = el.getBoundingClientRect();
      if (r.width < 4 || r.height < 4 || r.bottom < 0 || r.top > vh || r.right < 0 || r.left > vw) continue;
      const st = getComputedStyle(el);
      if (st.visibility === "hidden" || st.display === "none" || +st.opacity === 0) continue;
      const cx = Math.min(vw - 1, Math.max(0, r.left + r.width / 2)), cy = Math.min(vh - 1, Math.max(0, r.top + r.height / 2));
      const top = document.elementFromPoint(cx, cy);
      const covered = !!top && !(el === top || el.contains(top) || top.contains(el));
      const n = out.length + 1;
      el.setAttribute("data-vx", String(n));
      const b = document.createElement("div");
      b.setAttribute("data-vx-box", "1");
      b.style.cssText = `position:fixed;left:${r.left - 2}px;top:${r.top - 2}px;width:${r.width + 4}px;height:${r.height + 4}px;` +
                        "border:2px solid #e00;pointer-events:none;z-index:2147483647;box-sizing:border-box";
      const t = document.createElement("span");
      t.textContent = String(n);
      t.style.cssText = "position:absolute;right:0;top:0;background:#e00;color:#fff;font:bold 11px Arial;padding:0 3px;line-height:13px";
      b.appendChild(t);
      document.documentElement.appendChild(b);
      const type = (el.getAttribute("type") || "").toLowerCase();
      const own = (type === "checkbox" || type === "radio") ? clean([...(el.labels || [])].map((l) => l.innerText).join(" ")) : "";
      const text = clean(type === "password" ? "" : (own || el.innerText || (type === "checkbox" || type === "radio" ? "" : el.value) || el.getAttribute("aria-label") || el.getAttribute("title") || el.getAttribute("placeholder") || "")).slice(0, 60);
      out.push({ n, tag: el.tagName.toLowerCase(), type, role: el.getAttribute("role") || "", text, q: clean(questionOf(el) || "").slice(0, 90),
                 covered, checked: !!el.checked, value: type === "password" ? "" : clean(el.value || "").slice(0, 40),
                 in_dialog: !!(dlg && dlg.contains(el)), disabled: !!(el.disabled || el.getAttribute("aria-disabled") === "true") });
    }
    return out;
  }

  function clearBoxes(stamps = false) {
    document.querySelectorAll("[data-vx-box]").forEach((e) => e.remove());
    const panel = document.getElementById("__jf_status");
    if (panel && panel.dataset.vxHidden) { panel.style.display = panel.dataset.vxHidden === "-" ? "" : panel.dataset.vxHidden; delete panel.dataset.vxHidden; }
    if (stamps) document.querySelectorAll("[data-vx]").forEach((e) => e.removeAttribute("data-vx"));
    return true;
  }

  // Act on box n: click / type value / tick / pick an option of a native select. Returns what happened in words.
  function boxAct(n, action, value) {
    const el = document.querySelector(`[data-vx="${n}"]`);
    if (!el) return "box gone";
    el.scrollIntoView({ block: "center" });
    if (action === "type") {
      if (el.tagName === "SELECT") {
        const want = String(value || "").toLowerCase().trim();
        const opt = [...el.options].find((o) => o.text.toLowerCase().trim() === want) || [...el.options].filter((o) => o.text.toLowerCase().includes(want)).length === 1 && [...el.options].find((o) => o.text.toLowerCase().includes(want));
        if (!opt) return "no such option";
        Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value").set.call(el, opt.value);
      } else if (el.isContentEditable) {
        el.focus();
        el.textContent = String(value || "");
      } else {
        el.focus();
        const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto, "value").set.call(el, String(value || ""));
      }
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      el.dispatchEvent(new Event("blur", { bubbles: true }));
      lastMutation = performance.now();
      return "typed";
    }
    if (el.tagName === "A" && el.target === "_blank") el.removeAttribute("target");
    el.click();
    lastMutation = performance.now();
    return "clicked";
  }

  window.__jfAgent = { snapshot, click, emptyRequired, waitReady, blockedState, showStatus, scrollThrough, markBoxes, clearBoxes, boxAct };
})();
