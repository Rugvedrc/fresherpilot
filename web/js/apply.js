/* APPLYING: is it working, what is it doing right now, what needs you, what happened. Plus the switch for live Easy Apply and a way to start a batch by hand. */
(() => {
  const { $, $$, esc, I, n, store, bus, api, toast, avatar, clock } = FP;
  const LABEL = { applied: "Applied", emailed: "Emailed", email_failed: "Email not sent", skipped: "Skipped", failed: "Failed", parked: "Needs you", waiting: "Needs you", resumed: "Continued", start: "Started", finished: "Finished" };
  const TONE = { applied: "good", emailed: "good", email_failed: "bad", skipped: "", failed: "bad", parked: "warn", waiting: "warn", resumed: "info", start: "info", finished: "good" };
  let root, offs = [], P = { platforms: [], jobs: [], blocked: [], never: [], tag: null, untagged: 0 }, off = new Set(), tagging = false, tagged = false, showAll = false;
  const secs = (iso) => Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
  const since = (iso) => { const m = Math.max(0, Math.round((Date.now() - Date.parse(iso || 0)) / 60000)); if (!iso || !Number.isFinite(m)) return "some time ago"; return m < 60 ? `${m} min ago` : m < 2880 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} days ago`; };
  const mmss = (iso) => { const s = secs(iso); return s >= 3600 ? `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };

  /* In-place DOM patch: untouched nodes stay untouched, so nothing flashes when the live view refreshes every 2 s. */
  const keyOf = (x) => (x.nodeType === 1 ? x.getAttribute("data-key") || x.getAttribute("data-uid") || "" : "");
  function patchKids(a, b) {
    const bk = [...b.childNodes];
    bk.forEach((nb, i) => {
      let na = a.childNodes[i]; const kb = keyOf(nb);
      if (kb && (!na || keyOf(na) !== kb)) { const hit = [...a.childNodes].find((x) => keyOf(x) === kb); if (hit) { a.insertBefore(hit, na || null); na = hit; } else { a.insertBefore(nb, na || null); return; } }
      if (!na) return void a.appendChild(nb);
      if (na.nodeType !== nb.nodeType || (na.nodeType === 1 && (na.tagName !== nb.tagName || keyOf(na) !== kb))) return void a.replaceChild(nb, na);
      if (na.nodeType === 3 || na.nodeType === 8) { if (na.nodeValue !== nb.nodeValue) na.nodeValue = nb.nodeValue; return; }
      for (const at of [...na.attributes]) if (!nb.hasAttribute(at.name)) na.removeAttribute(at.name);
      for (const at of [...nb.attributes]) if (na.getAttribute(at.name) !== at.value) na.setAttribute(at.name, at.value);
      if (na.tagName === "INPUT" && na !== document.activeElement) na.checked = nb.checked;
      patchKids(na, nb);
    });
    while (a.childNodes.length > bk.length) a.removeChild(a.lastChild);
  }
  const morph = (el, html) => { const t = el.cloneNode(false); t.innerHTML = html; patchKids(el, t); };
  FP.morph = morph;

  async function send(action, uid) {
    try { await api("/api/autoapply/command", { json: uid ? { action, uid } : { action } }); toast({ applied: "Marked as applied", skip: "Skipped", stop: "Stopped. The open job ends within a couple of seconds.", pause: "Paused after this job", resume: "Resumed", continue: uid ? "Queued: continues after the current job" : "Continuing", open: "Opening its tab…" }[action] || "Done", { kind: "good", ms: 2800 }); }
    catch (e) { toast(`Didn't work: ${e.message}`, { kind: "bad" }); }
    FP.pollNow();
  }
  FP.startAutoApply = async (pick) => {
    if (!FP.hasExtension()) return toast("The FresherPilot extension isn't active on this page. Reload it in chrome://extensions, then refresh.", { kind: "warn", ms: 8000 });
    if (!pick?.length) return toast("Pick at least one job.", { kind: "warn" });
    const ok = await FP.confirm({ title: `Apply to ${pick.length} job${pick.length === 1 ? "" : "s"}?`, text: "They're applied to one by one in background tabs, using your logins. Jobs that need you wait on the Now page while the run goes on.", ok: "Start applying" }); if (!ok) return;
    let kill = toast("Preparing: checking each job is still open… (a few seconds)", { ms: 0 });
    const btns = $$("[data-autoapply], #startBtn, #easyBtn"); btns.forEach((b) => b.classList.add("busy"));
    try {
      const start = await api("/api/autoapply", { json: pick.length === 1 ? { uids: pick, max: 1 } : { max: 0, pick } });
      if (!(start.queue || []).length) {
        kill(); toast(start.site_jobs ? `${start.site_jobs} company-site job${start.site_jobs === 1 ? "" : "s"} sent to the Playwright runner. A Chrome window opens on this computer and fills the application.` : "None of those jobs can be auto-applied right now (closed, already applied, or blocked).", { kind: start.site_jobs ? "good" : "warn", ms: 9000 });
        if (start.site_jobs) { FP.feedAdd("accent", "globe", `${start.site_jobs} company-site job(s) sent to the Playwright runner`); FP.go("apply"); } return;
      }
      if (start.site_jobs) toast(`${start.site_jobs} company-site job(s) went to the Playwright runner; the rest run in your browser.`, { ms: 6000 });
      kill(); kill = toast("Handing the run to your browser extension…", { ms: 0 });
      const ext = await FP.toExtension({ type: "jf-autoapply-start", start });
      if (ext && ext.ok === false) { await api("/api/autoapply/reset", { method: "POST" }); throw new Error(ext.error || "The extension didn't start the run."); }
      kill(); toast("Applying has started. Watch it here.", { kind: "good" }); FP.feedAdd("accent", "bolt", `Auto-apply started on ${pick.length} job${pick.length === 1 ? "" : "s"}`); FP.go("apply");
    } catch (e) { kill(); toast(e.message, { kind: "bad", ms: 10000 }); }
    finally { btns.forEach((b) => b.classList.remove("busy")); }
  };

  async function extCheck() {
    const box = $("#extWarn", root); if (!box) return;
    try {
      const want = (await api("/api/extension/version", { quiet: true })).version, have = document.documentElement.dataset.jobfinderExtension || "";
      if (!have) { box.hidden = false; box.innerHTML = `<div class="notice warn">${I("alert")}<div><b>The FresherPilot extension isn't active on this page.</b> Open <code>chrome://extensions</code>, make sure it's on, then refresh this page. Applying needs it.</div></div>`; }
      else if (want && have !== want) { box.hidden = false; box.innerHTML = `<div class="notice warn">${I("alert")}<div class="grow"><b>The extension is out of date:</b> Chrome runs ${esc(have)}, the app has ${esc(want)}. Press reload on FresherPilot in <code>chrome://extensions</code>, then refresh.</div><button class="btn sm" id="extReload">Try reloading it here</button></div>`; $("#extReload", root).onclick = async () => { try { await FP.toExtension({ type: "jf-reload" }, 4000); } catch {} toast("Reloading the extension… refresh in a few seconds", { kind: "good" }); setTimeout(() => location.reload(), 3500); }; }
      else box.hidden = true;
    } catch {}
  }

  /* ---------------------------------------------------------------- live view */
  const STAGES = ["Opening the job", "Filling the form", "Sending", "Done"];
  const stageOf = (t) => { t = String(t || "").toLowerCase(); if (/submitted|application sent|applied|confirmed/.test(t)) return 3; if (/submit|review|send application|finish|dry run/.test(t)) return 2; if (/fill|form|answer|field|plan|upload|resume|repair/.test(t)) return 1; return 0; };
  const plain = (st) => {
    const t = String(st.text || ""); if (st.who === "browser") return t; let m;
    if (/^job_detail/.test(t)) return "Reading the job page"; if ((m = t.match(/^form @ \S+ fields=(\d+)/))) return `Reading the form (${m[1]} fields)`; if ((m = t.match(/^AI plan \((\d+)\):\s*(.*)/))) return `Filled ${m[1]} fields. ${m[2].slice(0, 90)}`;
    if ((m = t.match(/^click '(.*)'/))) return `Pressing '${m[1]}'`; if (/page looks empty|still loading/.test(t)) return "Waiting for the page to load"; if (/saved login/.test(t)) return "Using your saved login";
    if (/^(unknown|signin|create_account|otp)/.test(t)) return "Handling the sign-in step"; return t.replace(/\s+@\s+\S+/, "").slice(0, 120);
  };
  const REASON = (d) => String(d || "").replace(/^company site \(Playwright\):?\s*/i, "").replace(/^needs you:\s*/i, "").slice(0, 150);

  function renderLive() {
    const s = FP.live.apply; const box = $("#live", root); if (!s || !box) return;
    const site = s.site || {}, browserOn = !!s.running, siteOn = !!site.running, working = browserOn || siteOn, lv = s.live || {};
    const silent = browserOn && s.ext_seen_s !== null && s.ext_seen_s > 25, cur = browserOn ? s.current : site.current;
    const steps = [...(browserOn ? (s.steps || []).filter((x) => !cur || x.uid === cur.uid) : []), ...(siteOn ? site.steps || [] : [])].sort((a, b) => Date.parse(a.at) - Date.parse(b.at)).slice(-6);
    const stage = steps.length ? Math.max(...steps.slice(-3).map((x) => stageOf(x.text))) : 0;
    const lastStart = s.log.map((e) => e.event).lastIndexOf("start"), run = s.log.slice(Math.max(0, lastStart)).filter((e) => ["applied", "emailed", "skipped", "failed"].includes(e.event)), cnt = (ev) => run.filter((e) => e.event === ev).length, parked = s.parked || [];
    const state = silent ? ["bad", "The browser extension stopped answering", `No sign of it for ${s.ext_seen_s} s. Reload it in chrome://extensions, then press Reset.`]
      : s.waiting_for_browser ? ["wait", "Waking the browser extension…", "Chrome picks the run up within about 30 seconds."]
      : s.paused ? ["wait", "Paused", "It stops after the job in progress. Press Resume to carry on."]
      : working ? ["work", cur?.title ? `Applying: ${cur.title}` : "Applying…", `${cur?.company ? esc(cur.company) + " · " : ""}${browserOn ? "in your browser" : "in its own Chrome window"}${s.current_at && browserOn ? " · " + mmss(s.current_at) : ""}`]
      : lv.on && (s.ext_poll_s === null || s.ext_poll_s === undefined || s.ext_poll_s > 90) ? ["wait", "Waiting for Chrome", "Live apply is on but the extension isn't answering. Open Chrome with FresherPilot, or reload the extension in chrome://extensions."]
      : ["ok", lv.on ? "Watching for new approved jobs" : "Idle", run.length ? `Last run: ${cnt("applied")} applied, ${cnt("skipped")} skipped, ${cnt("failed")} failed.` : lv.on ? "The moment one arrives it is applied to. You don't need to do anything." : "Live apply is off. Turn it on, or start a batch below."];
    const doneN = (s.applied || 0) + (s.skipped || 0) + (s.failed || 0) + parked.length, pct = s.total ? Math.min(100, Math.round((100 * doneN) / s.total)) : 0;
    const dotc = { ok: "ok", work: "busy", wait: "warn", bad: "bad" }[state[0]];
    morph(box, `<div class="now-top"><span class="dot ${dotc}" style="width:14px;height:14px"></span><div class="grow"><h2 class="ellipsis">${esc(state[1])}</h2><div class="sub">${state[2]}</div></div>
      <div class="row" style="gap:8px">${browserOn ? (s.paused ? `<button class="btn good" data-cmd="resume">${I("play")} Resume</button>` : `<button class="btn" data-cmd="pause">${I("pause")} Pause</button>`) + `<button class="btn" data-cmd="skip">Skip this job</button>` : ""}${working ? `<button class="btn danger" data-cmd="stop">${I("x")} Stop everything</button>` : ""}${silent || s.waiting_for_browser ? `<button class="btn ghost" id="resetBtn">Reset</button>` : ""}</div></div>
      ${working ? `<div class="stage">${STAGES.map((nm, i) => `<div class="${i < stage ? "done" : i === stage ? "now" : ""}"><i></i>${nm}</div>`).join("")}</div>` : ""}
      ${browserOn && s.total ? `<div class="row nowrap" style="gap:12px;margin-top:16px"><div class="bar-p grow"><i style="width:${pct}%"></i></div><span class="small muted num">${Math.min(doneN, s.total)} of ${s.total}</span></div>` : ""}
      ${working ? `<div class="steps">${steps.length ? [...steps].reverse().map((x, i) => `<div data-key="${esc(x.at)}|${esc(String(x.text).slice(0, 24))}" class="stp ${i === 0 ? "latest" : ""}"><time>${clock(x.at)}</time><span>${esc(plain(x))}</span></div>`).join("") : `<div class="stp latest"><span>Starting…</span></div>`}</div>` : ""}
      <div class="counts"><div><b>${cnt("applied")}</b><span>Applied</span></div><div><b>${cnt("emailed")}</b><span>Emailed</span></div><div><b>${cnt("skipped")}</b><span>Skipped</span></div><div><b>${cnt("failed")}</b><span>Failed</span></div><div><b>${parked.length}</b><span>Need you</span></div></div>`);
    box.className = "now-card " + state[0];
    const sw = $("#liveBox", root);
    morph(sw, `<div class="row between nowrap"><div class="grow"><b>Apply to new approved jobs automatically</b><div class="sub">${lv.on ? "Easy Apply jobs (in your Chrome) and company-site jobs (their own Chrome window) are applied to as soon as they arrives, without waiting for you." : "Off. Jobs wait in Jobs until you apply."}</div>${lv.note && lv.on ? `<div class="small muted" style="margin-top:6px">Right now: ${esc(lv.note)}${lv.started ? ` · ${lv.started} started since the app began` : ""}</div>` : ""}</div>
      <div class="row" style="gap:8px">${lv.paused_s ? `<button class="btn sm" data-live="1">Resume now</button>` : ""}<button class="btn ${lv.on ? "" : "primary"}" data-live="${lv.on ? 0 : 1}">${lv.on ? "Turn off" : "Turn on"}</button></div></div>`);
  }
  function renderLists() {
    const s = FP.live.apply; if (!s) return;
    const parked = s.parked || [], nxt = s.next || [], sq = (s.site || {}).queue || [];
    const sig = JSON.stringify([parked.map((p) => p.uid), nxt.map((x) => x.uid), sq.map((x) => x.uid), s.log.length, showAll]); if (root._lsig === sig) return; root._lsig = sig;
    const needs = $("#needs", root), q = $("#queue", root), res = $("#results", root);
    needs.hidden = !parked.length;
    morph(needs, parked.length ? `<h2>${I("hand")} Needs you <span class="chip warn">${parked.length}</span></h2><div class="card">${parked.map((p) => `<div class="item" data-uid="${esc(p.uid)}">${avatar(p.company || p.title)}<div class="grow"><div class="ellipsis" style="font-weight:650">${esc(p.title || p.uid)}</div><div class="small muted">${esc(REASON(p.reason || p.detail))}${p.company ? " · " + esc(p.company) : ""}</div></div><button class="btn sm" data-p="open">Open tab</button><button class="btn sm primary" data-p="continue">Continue</button><button class="btn sm" data-p="applied">I applied</button><button class="btn sm" data-p="skip">Skip</button></div>`).join("")}</div>` : "");
    const waiting = nxt.length + sq.length; q.hidden = !waiting;
    morph(q, waiting ? `<h2>Up next <span class="faint small" style="font-weight:500">${nxt.length} in the browser${sq.length ? `, ${sq.length} on company sites` : ""}</span></h2><div class="card">${[...nxt.slice(0, 6), ...sq.slice(0, 4).map((x) => ({ ...x, source: "Company site" }))].map((j) => `<div class="item"><div class="grow"><div class="ellipsis" style="font-weight:600">${esc(j.title || j.uid)}</div><div class="small muted ellipsis">${esc(j.company || "")}${j.source ? " · " + esc(j.source) : ""}</div></div></div>`).join("")}</div>` : "");
    const lastStart = s.log.map((e) => e.event).lastIndexOf("start"), ev = ["applied", "emailed", "email_failed", "skipped", "failed", "parked"];
    const all = [...s.log].filter((e) => ev.includes(e.event)).reverse(), thisRun = all.filter((e) => s.log.indexOf(e) >= Math.max(0, lastStart)), rows = showAll ? all.slice(0, 60) : thisRun.slice(0, 30);
    morph(res, `<div class="row between" style="margin-bottom:12px"><h2 style="margin:0">${showAll ? "Recent results" : "This run"}</h2><button class="chip" id="moreBtn">${showAll ? "This run only" : "Show earlier runs"}</button></div><div class="card">${rows.length ? rows.map((e) => `<div class="log-row" data-key="${esc(e.at)}${esc(e.event)}${esc(e.uid || "")}"><time>${clock(e.at)}</time><span class="chip ${TONE[e.event] || ""}">${esc(LABEL[e.event] || e.event)}</span><div class="grow"><div class="ellipsis" style="font-weight:600">${esc(e.title || e.uid || "")}${e.company ? ` <span class="muted" style="font-weight:400">· ${esc(e.company)}</span>` : ""}</div>${e.detail ? `<div class="small muted ellipsis">${esc(REASON(e.detail))}</div>` : ""}</div></div>`).join("") : `<p class="muted">Nothing yet. Results appear here as each job finishes.</p>`}</div>`);
  }

  /* ---------------------------------------------------------------- start a batch by hand */
  const ticked = () => $$("#platforms input:checked", root).map((x) => x.value);
  function shownJobs() { const plats = new Set(ticked()), hours = +$("#hours", root).value || 0, cut = hours ? Date.now() - hours * 3600e3 : 0, q = $("#q", root).value.trim().toLowerCase(); return P.jobs.filter((x) => plats.has(x.source) && (!cut || Date.parse(x.found || 0) >= cut) && (!q || `${x.title} ${x.company}`.toLowerCase().includes(q))); }
  const picked = () => shownJobs().filter((x) => !off.has(x.uid));
  function renderChooser(rebuild) {
    const saved = store.get("aa.plats", null);
    if (rebuild || !$("#platforms", root).dataset.built) { $("#platforms", root).innerHTML = P.platforms.length ? P.platforms.map((p) => { const on = saved ? saved.includes(p.source) : p.source !== "Internshala"; return `<label class="plat ${on ? "on" : ""}"><input type="checkbox" value="${esc(p.source)}" ${on ? "checked" : ""}> ${esc(p.source)} <span class="faint">${n(p.total ?? 0)}</span></label>`; }).join("") : '<span class="faint">No approved jobs yet.</span>'; $("#platforms", root).dataset.built = "1"; }
    const list = shownJobs(), sel = list.filter((x) => !off.has(x.uid)), easy = sel.filter((x) => x.mode === "easy"), site = sel.filter((x) => x.mode === "site");
    $("#startSummary", root).innerHTML = P.jobs.length ? `<b class="num">${n(list.length)}</b> job${list.length === 1 ? "" : "s"} in this window: <b>${easy.length}</b> Easy Apply, <b>${site.length}</b> on company sites${P.tag?.running ? ` · still checking ${n(P.tag.total - P.tag.done)} LinkedIn jobs` : P.untagged ? ` · ${P.untagged} not checked yet` : ""}` : "Loading jobs…";
    $("#easyBtn", root).innerHTML = easy.length ? `${I("bolt")} Apply to ${easy.length} Easy Apply job${easy.length === 1 ? "" : "s"}` : `${I("bolt")} No Easy Apply jobs here`; $("#easyBtn", root).disabled = !easy.length;
    $("#startBtn", root).innerHTML = sel.length ? `${I("play")} Apply to all ${n(sel.length)} (incl. company sites)` : `${I("play")} Start`; $("#startBtn", root).disabled = !sel.length;
    $("#pickCount", root).textContent = `${n(sel.length)} ticked of ${n(list.length)}`;
    $("#pickList", root).innerHTML = list.length ? list.slice(0, 250).map((x) => `<label class="pick-row"><input type="checkbox" class="check" data-job="${esc(x.uid)}" ${off.has(x.uid) ? "" : "checked"} style="width:18px;height:18px"><div class="grow"><div class="ellipsis" style="font-weight:600">${esc(x.title)}</div><div class="small muted ellipsis">${esc(x.company || "")} · ${esc(x.source)} · ${since(x.found)}</div></div><span class="chip ${x.mode === "easy" ? "good" : ""}">${x.mode === "easy" ? "Easy Apply" : x.mode === "site" ? "Company site" : "Checking…"}</span></label>`).join("") : '<p class="faint small" style="padding:10px 0">No jobs match.</p>';
    $("#nBlocked", root).textContent = P.blocked.length; $("#blockedList", root).innerHTML = P.blocked.map((c) => `<span class="chip outline">${esc(c)} <button class="link" data-unblock="${esc(c)}" aria-label="Unblock">✕</button></span>`).join("") || '<span class="faint small">None</span>';
    $("#companies", root).innerHTML = [...new Set(P.jobs.map((x) => x.company))].sort().map((c) => `<option value="${esc(c)}">`).join("");
    $("#nNever", root).textContent = P.never.length; $("#neverList", root).innerHTML = P.never.length ? P.never.slice(0, 200).map((x) => `<div class="item"><div class="grow ellipsis"><b>${esc(x.title || x.uid)}</b> <span class="muted">· ${esc(x.company || "")}</span></div><button class="btn sm" data-allow="${esc(x.uid)}">Allow again</button></div>`).join("") : '<p class="faint small">None</p>';
  }
  async function loadChooser(quiet) {
    try { P = await api("/api/autoapply/preview", { quiet: true }); renderChooser(true); if (P.untagged && !P.tag?.running && !tagged) { tagged = true; await api("/api/autoapply/tag", { method: "POST", quiet: true }); watchTag(); } else if (P.tag?.running) watchTag(); }
    catch { if (!quiet) $("#platforms", root).innerHTML = '<span class="faint">Couldn\'t load the jobs.</span>'; }
  }
  async function watchTag() {
    if (tagging) return; tagging = true; let last = Date.now();
    try { for (;;) { if (!root.isConnected) break; const t = await api("/api/autoapply/tag", { quiet: true }); P.tag = t; if (!t.running) break; if (Date.now() - last > 20000) { last = Date.now(); P = await api("/api/autoapply/preview", { quiet: true }); renderChooser(true); } else renderChooser(false); await FP.sleep(2500); } } finally { tagging = false; }
    if (root.isConnected) { P = await api("/api/autoapply/preview", { quiet: true }).catch(() => P); renderChooser(true); }
  }
  async function choose(body) { try { await api("/api/autoapply/choices", { json: body }); toast({ block: `Never applying to ${body.company}`, unblock: `${body.company} allowed again`, never: "Left out for good", allow: "Can be auto-applied again" }[body.action] || "Saved", { kind: "good" }); await loadChooser(true); } catch (e) { toast(e.message, { kind: "bad" }); } }

  FP.views.apply = {
    async mount(el) {
      root = el; tagged = false; showAll = false; off = new Set();
      root.innerHTML = `<div class="page-head"><h1>Applying</h1><p>Whether it's working, what it's doing this second, and what needs you.</p></div>
        <div id="extWarn" hidden style="margin-bottom:14px"></div>
        <section class="now-card" id="live"><div class="sk block" style="height:130px"></div></section>
        <section class="card flat" id="liveBox" style="margin-top:14px"></section>
        <section class="sect" id="needs" hidden></section>
        <div class="two"><section id="results"></section><section id="queue" hidden></section></div>
        <section class="sect"><h2>Start a batch yourself</h2><div class="card" id="chooser">
          <div class="muted" id="startSummary" style="margin-bottom:12px"></div>
          <div class="row" style="gap:10px;margin-bottom:14px"><select class="select" id="hours" style="width:190px"><option value="3">Last 3 hours</option><option value="12">Last 12 hours</option><option value="24" selected>Last 24 hours</option><option value="72">Last 3 days</option><option value="">Any time</option></select><div class="row" id="platforms" style="gap:6px"></div></div>
          <div class="row" style="gap:10px"><button class="btn primary lg" id="easyBtn" disabled></button><button class="btn lg" id="startBtn" disabled></button></div>
          <details style="margin-top:16px"><summary class="link">Choose individual jobs (<span id="pickCount">0</span>)</summary>
            <div class="row" style="margin:10px 0;gap:8px"><div class="search grow"><svg class="icon" viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg><input class="input" id="q" placeholder="Search title or company"></div><button class="chip" data-pick="all">Tick all</button><button class="chip" data-pick="none">Untick all</button></div><div class="pick" id="pickList"></div></details>
          <details style="margin-top:12px"><summary class="link">Never apply to… (<span id="nBlocked">0</span> companies, <span id="nNever">0</span> jobs)</summary>
            <div class="row" style="margin:10px 0"><input class="input" id="blockInput" list="companies" placeholder="Company name" style="max-width:300px"><datalist id="companies"></datalist><button class="btn" id="blockBtn">Block company</button></div><div class="row" id="blockedList" style="gap:6px"></div><div id="neverList" style="margin-top:10px"></div></details>
        </div></section>`;
      root.onclick = (e) => {
        const t = (s) => e.target.closest(s);
        const cm = t("[data-cmd]"); if (cm) return send(cm.dataset.cmd);
        const lv = t("[data-live]"); if (lv) return api("/api/autoapply/live", { json: { on: lv.dataset.live === "1" } }).then(() => { toast(lv.dataset.live === "1" ? "New Easy Apply jobs will be applied to automatically." : "Automatic applying is off.", { kind: "good" }); FP.pollNow(); }).catch((x) => toast(x.message, { kind: "bad" }));
        const pk = t("[data-p]"); if (pk) { pk.disabled = true; setTimeout(() => (pk.disabled = false), 4000); return send(pk.dataset.p, pk.closest("[data-uid]").dataset.uid); }
        if (t("#resetBtn")) return api("/api/autoapply/reset", { method: "POST" }).then(() => toast("Reset. You can start again.", { kind: "good" }));
        if (t("#moreBtn")) { showAll = !showAll; root._lsig = ""; return renderLists(); }
        const pc = t("[data-pick]"); if (pc) { shownJobs().forEach((x) => (pc.dataset.pick === "all" ? off.delete(x.uid) : off.add(x.uid))); return renderChooser(); }
        const nv = t("[data-allow]"); if (nv) return choose({ action: "allow", uid: nv.dataset.allow }); const ub = t("[data-unblock]"); if (ub) return choose({ action: "unblock", company: ub.dataset.unblock });
        if (t("#blockBtn")) { const c = $("#blockInput", root).value.trim(); if (c) { $("#blockInput", root).value = ""; choose({ action: "block", company: c }); } }
        if (t("#startBtn")) FP.startAutoApply(picked().map((x) => x.uid)); if (t("#easyBtn")) FP.startAutoApply(picked().filter((x) => x.mode === "easy").map((x) => x.uid));
      };
      root.onchange = (e) => {
        if (e.target.closest("#platforms")) { store.set("aa.plats", ticked()); $$(".plat", root).forEach((l) => l.classList.toggle("on", l.querySelector("input").checked)); renderChooser(); }
        else if (e.target.dataset.job) { e.target.checked ? off.delete(e.target.dataset.job) : off.add(e.target.dataset.job); renderChooser(); } else if (e.target.id === "hours") { store.set("aa.hours", e.target.value); renderChooser(); }
      };
      $("#q", root).oninput = () => renderChooser(); const h = store.get("aa.hours", null); if (h !== null) $("#hours", root).value = h;
      const tick = () => { if (root.isConnected) { renderLive(); renderLists(); } };
      offs.push(bus.on("live", tick)); const tk = setInterval(tick, 2000); offs.push(() => clearInterval(tk));
      if (FP.live.apply) tick(); loadChooser(); extCheck();
    },
    unmount() { offs.forEach((f) => f()); offs = []; },
  };
})();
