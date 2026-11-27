/* JOBS: a plain list on the left, one job on the right. Three views (New / Applied / All), a search box, and a small Filters panel for the rest.
   Keys: j / k move, o open, a applied, v seen, / search, Esc close. */
(() => {
  const { $, $$, esc, I, n, store, bus, api, toast, safeUrl, postedLabel, avatar } = FP;
  const O = () => FP.outreach;
  const PAGE = 50;
  let root, offs = [], S, listEl, detEl, kits = {}, tab = "desc", shown = [], pageN = PAGE;

  const days = (j) => (j.posted_days === null || j.posted_days === undefined || j.posted_days === "" ? 999 : +j.posted_days);
  const isNew = (j) => FP.isFresh(j);   // same rule as Telegram and the Now page: unopened and posted in the last 30 h
  const unseen = (j) => j.status !== "reject" && !j.visited_at && !j.application;
  const company = (j) => j.employer || j.company || "Company not shown";
  const defaults = () => ({ q: "", view: store.get("jobs.view", "new"), sources: [], easy: false, strong: false, sort: store.get("jobs.sort", "newest"), days: store.get("jobs.days", ""), pending: false, rejected: false, sel: null });
  const VIEWS = [["new", "New"], ["applied", "Applied"], ["all", "All"]];
  const inView = { new: isNew, applied: (j) => !!j.application, all: () => true };

  function visible() {
    const q = S.q.trim().toLowerCase(), src = new Set(S.sources), maxd = S.days ? +S.days : null, ok = inView[S.view] || inView.all;
    const out = FP.data.jobs.filter((j) => {
      if (j.status === "reject" && !S.rejected) return false; if (j.status === "unchecked" && !S.pending) return false;
      if (src.size && !src.has(j.source)) return false; if (maxd !== null && days(j) > maxd) return false; if (S.easy && j.apply_mode !== "easy") return false; if (S.strong && j.ai_fit !== "strong") return false;
      if (!ok(j)) return false;
      if (q) { const hay = `${j.title} ${j.employer || ""} ${j.company || ""} ${j.location || ""} ${(j.skills || []).join(" ")} ${(j.ai_stack || []).join(" ")}`.toLowerCase(); if (!q.split(/\s+/).every((w) => hay.includes(w))) return false; }
      return true;
    });
    const rank = (j) => (j.status === "keep" ? 0 : j.status === "unchecked" ? 1 : 2), seen = (j) => (j.visited_at ? 1 : 0), fit = (j) => (j.ai_fit === "strong" ? 0 : j.ai_fit === "partial" ? 1 : 2), found = (j) => -Date.parse(j.first_seen || 0) || 0;
    out.sort(S.sort === "fit" ? (a, b) => rank(a) - rank(b) || fit(a) - fit(b) || days(a) - days(b) : S.sort === "found" ? (a, b) => rank(a) - rank(b) || found(a) - found(b) : (a, b) => rank(a) - rank(b) || days(a) - days(b) || seen(a) - seen(b));
    return out;
  }

  /* ---------------------------------------------------------------- list */
  function row(j) {
    const rej = j.status === "reject", fresh = unseen(j);
    return `<div class="job${S.sel === j.uid ? " sel" : ""}${j.visited_at ? " seen" : ""}" data-uid="${esc(j.uid)}" role="button" tabindex="-1">${avatar(company(j))}
      <div class="grow"><div class="t">${fresh ? '<span class="dot busy" title="New"></span>' : ""}<span class="ellipsis">${esc(j.title)}</span></div><div class="c ellipsis">${esc(company(j))}${j.location ? " · " + esc(j.location) : ""}</div></div>
      <div class="side"><span>${esc(postedLabel(j))}</span><span class="row" style="gap:4px">${j.apply_mode === "easy" ? `<span title="Easy Apply: one click">${I("bolt", "sm")}</span>` : ""}${j.application ? `<span style="color:var(--ok)" title="Applied">${I("check", "sm")}</span>` : j.status === "unchecked" ? '<span class="chip warn">AI pending</span>' : rej ? `<span class="chip bad">${esc(FP.CATEGORY[j.ai_category] || "Filtered")}</span>` : j.ai_fit === "strong" ? '<span class="fit strong">Strong fit</span>' : ""}</span></div></div>`;
  }
  function counts() {
    const base = FP.data.jobs.filter((j) => j.status !== "reject"); const c = { new: base.filter(isNew).length, applied: base.filter((j) => j.application).length, all: base.length };
    $("#views", root).innerHTML = VIEWS.map(([k, l]) => `<button class="${S.view === k ? "on" : ""}" data-view="${k}">${l} <span class="n">${n(c[k])}</span></button>`).join("");
    const sc = {}; for (const j of base) sc[j.source] = (sc[j.source] || 0) + 1;
    $("#srcs", root).innerHTML = Object.entries(sc).sort((a, b) => b[1] - a[1]).map(([s, c2]) => `<button class="chip ${S.sources.includes(s) ? "on" : ""}" data-src="${esc(s)}">${esc(s)} <span style="opacity:.6">${n(c2)}</span></button>`).join("");
    const active = S.sources.length + (S.easy ? 1 : 0) + (S.strong ? 1 : 0) + (S.days ? 1 : 0) + (S.pending ? 1 : 0) + (S.rejected ? 1 : 0);
    $("#fcount", root).textContent = active ? active : ""; $("#fcount", root).hidden = !active;
  }
  function renderList(keep) {
    shown = visible(); const sc = listEl.scrollTop;
    $("#meta", root).innerHTML = `<span>${n(shown.length)} job${shown.length === 1 ? "" : "s"}</span><span>${FP.jobsLoading ? "loading…" : ""}</span>`;
    if (!shown.length) listEl.innerHTML = FP.jobsLoading ? Array.from({ length: 7 }, () => '<div class="job"><div class="sk" style="width:40px;height:40px"></div><div class="grow"><div class="sk line" style="width:70%"></div><div class="sk line" style="width:45%"></div></div></div>').join("")
      : `<div class="empty"><div class="art">${I("search")}</div><h3>${S.view === "new" && !S.q ? "You're all caught up" : "No jobs match"}</h3><p>${S.view === "new" && !S.q ? "New matches appear here as they arrive." : "Try another view or clear the filters."}</p>${S.q || S.sources.length || S.easy || S.strong || S.days ? '<button class="btn sm" data-reset style="margin-top:12px">Clear filters</button>' : ""}</div>`;
    else listEl.innerHTML = shown.slice(0, pageN).map(row).join("") + (shown.length > pageN ? `<div style="padding:14px;text-align:center"><button class="btn sm" data-more>Show more (${n(shown.length - pageN)})</button></div>` : "");
    if (keep) listEl.scrollTop = sc;
  }
  const rerender = () => { counts(); renderList(false); };

  /* ---------------------------------------------------------------- detail */
  const fpTag = (url, uid) => { try { const u = new URL(url); if (!/^https?:$/.test(u.protocol) || u.searchParams.has("fp_job") || !uid) return url; u.searchParams.set("utm_source", "fresherpilot"); u.searchParams.set("utm_medium", "app"); u.searchParams.set("fp_job", uid); return u.toString(); } catch { return url; } };
  const KIT = [["cover_letter", "Cover letter"], ["why_hire_me", "Why should we hire you?"], ["about_me", "Tell us about yourself"], ["relevant_project", "Most relevant project"], ["why_this_company", "Why this company / role?"], ["linkedin_note", "LinkedIn connection note"], ["email_subject", "Cold email: subject"], ["email_body", "Cold email: body"]];
  function yearsChip(j) {
    if (j.open_to_skilled) return `<span class="chip warn" title="${esc("Lists years but says: " + j.open_to_skilled)}">Lists ${j.ai_years >= 1 ? j.ai_years + "+ yrs" : "years"} · skilled freshers OK</span>`;
    if (j.ai_category === "stretch") return `<span class="chip warn">Stretch · asks 1 yr</span>`;
    if (j.ai_freshers) return `<span class="chip good">Freshers welcome</span>`;
    if (j.ai_intern_credit) return `<span class="chip warn">1 yr · internships count</span>`;
    if (typeof j.ai_years === "number") return `<span class="chip ${j.ai_years >= 1 ? "bad" : "warn"}">Needs ${j.ai_years < 1 ? Math.round(j.ai_years * 12) + " months" : j.ai_years + "+ yr"}</span>`;
    return "";
  }
  function why(j) {
    if (j.status === "unchecked") return `<div class="notice warn">${I("clock")}<div><b>Waiting for the AI.</b> It starts by itself; this fills in when the job is rated.</div></div>`;
    const rej = j.status === "reject";
    return `<div class="why"><h3>${rej ? "Why it was filtered out" : "Why it matched"}</h3><p>${esc(rej ? FP.CATEGORY[j.ai_category] || "Not relevant" : j.ai_reason || "")}${rej && j.ai_reason ? ": " + esc(j.ai_reason) : ""}</p>${j.ai_fit_reason && !rej ? `<p class="muted" style="margin-top:6px"><b style="color:var(--text)">Your skills:</b> ${esc(j.ai_fit_reason)}</p>` : ""}${j.ai_evidence ? `<div class="quote">“${esc(j.ai_evidence)}”</div>` : ""}
      <div class="row" style="gap:6px;margin-top:12px">${rej ? "" : yearsChip(j)}${j.ai_fit === "strong" ? '<span class="chip good">Strong skill fit</span>' : j.ai_fit === "partial" ? '<span class="chip">Partial skill fit</span>' : ""}${(j.ai_stack || []).slice(0, 6).map((t) => `<span class="chip outline">${esc(t)}</span>`).join("")}</div></div>`;
  }
  function instr(j) {
    const x = j.apply_instructions; if (!x) return "";
    const links = (x.links || []).map((u) => `<li>${I("external")}<a class="v grow" href="${esc(/^https?:/i.test(u) ? u : "https://" + u)}" target="_blank" rel="noopener">${esc(u)}</a></li>`).join("");
    const emails = (x.emails || []).map((e) => `<li>${I("mail")}<a class="v grow" href="mailto:${esc(e)}${x.subject_line ? "?subject=" + encodeURIComponent(x.subject_line) : ""}">${esc(e)}</a><button class="btn ghost sm icon-only" data-copy="${esc(e)}">${I("copy", "sm")}</button></li>`).join("");
    return `<div class="notice warn">${I("alert")}<div class="grow"><b>This post has its own way to apply</b><p style="margin-top:4px">${esc(x.summary || "")}</p>${x.subject_line ? `<p class="small">Required subject: <code>${esc(x.subject_line)}</code></p>` : ""}${links || emails ? `<ul class="contact-list" style="margin-top:8px">${links}${emails}</ul>` : ""}</div></div>`;
  }
  function kitHtml(j) {
    if (j.status === "reject") return `<div class="empty"><p>Filtered-out jobs don't get an apply kit.</p></div>`;
    const k = kits[j.uid] || {};
    const btn = `<button class="btn sm ${k.data ? "" : "primary"}" data-kit="${esc(j.uid)}" ${k.loading ? "disabled" : ""}>${I("sparkle", "sm")} ${k.data ? "Write again" : "Write it for this job"}</button>`;
    let body;
    if (k.loading) body = `<div class="col"><div class="row"><span class="spinner"></span><span class="muted">Writing your cover letter and answers… (10–30 s)</span></div><div class="sk block"></div></div>`;
    else if (k.error) body = `<div class="notice bad">${I("alert")}<div>${esc(k.error)}</div></div>`;
    else if (!k.data) body = `<p class="muted">A cover letter, "why should we hire you?", "about yourself" and outreach messages, written from your resume for this exact job.</p>`;
    else body = KIT.filter(([x]) => k.data[x]).map(([x, t]) => `<details class="kit-item" ${x === "cover_letter" ? "open" : ""}><summary>${t}</summary><div class="txt">${esc(k.data[x])}</div><div style="padding:0 14px 14px"><button class="btn sm" data-copy="${esc(k.data[x])}">${I("copy", "sm")} Copy</button></div></details>`).join("");
    return `<div class="card"><div class="card-head"><h3>Apply kit</h3>${btn}</div>${body}</div>`;
  }
  async function loadKit(uid, gen) {
    const j = FP.job(uid); if (!j || j.status === "reject") return; const cur = kits[uid]; if (cur && (cur.loading || (cur.data && !gen))) return;
    kits[uid] = { ...(cur || {}), loading: !!gen, error: null }; if (S.sel === uid) renderDetail();
    try { const r = await api(`/api/applykit?uid=${encodeURIComponent(uid)}${gen ? (cur?.data ? "&refresh=true" : "") : "&generate=false"}`, { quiet: true }); kits[uid] = { loading: false, data: r.kit }; }
    catch (e) { kits[uid] = { loading: false, data: cur?.data, error: e.message }; }
    if (S.sel === uid) renderDetail();
  }
  async function loadDesc(uid) {
    const j = FP.job(uid); if (!j || !j.lazy_description || j._dl) return; j._dl = true;
    try { const r = await api(`/api/job/description?uid=${encodeURIComponent(uid)}`, { quiet: true }); j.description = r.description || ""; j.lazy_description = false; } catch {} finally { j._dl = false; }
    const el = $(`[data-desc="${CSS.escape(uid)}"]`, detEl); if (el) el.textContent = j.description || "No description.";
  }
  function renderDetail() {
    const j = S.sel && FP.job(S.sel); document.body.classList.toggle("show-detail", !!j);
    if (!j) { detEl.innerHTML = `<div class="placeholder"><div><div class="empty" style="padding:0"><div class="art">${I("briefcase")}</div></div><p class="big" style="margin-top:12px">Pick a job</p><p style="margin-top:4px">You'll see why it matched, and what to do next.</p></div></div>`; return; }
    const url = fpTag(safeUrl(j.url), j.uid), rej = j.status === "reject", app = j.application;
    if (j.lazy_description) setTimeout(() => loadDesc(j.uid), 0);
    const meta = [[j.location, "pin"], [j.experience && !/^not /i.test(j.experience) ? j.experience : "", "briefcase"], [j.salary && !/^not /i.test(j.salary) ? j.salary : "", "star"], [postedLabel(j), "clock"], [j.source, "globe"]].filter(([x]) => x);
    const also = j.also_on?.length ? `<div class="faint small">Also on: ${j.also_on.map((a) => (safeUrl(a.url) ? `<a class="link" href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.source)} ↗</a>` : esc(a.source))).join(" · ")}</div>` : "";
    detEl.innerHTML = `<div class="in"><button class="btn sm back-btn" data-back>${I("back", "sm")} All jobs</button>
      <div class="jhead">${avatar(company(j), "lg")}<div class="grow"><h2>${esc(j.title)}</h2><div class="co">${esc(company(j))}</div><div class="jmetaline">${meta.map(([x, i]) => `<span>${I(i, "sm")}${esc(x)}</span>`).join("")}</div></div></div>
      ${j.blog_url && safeUrl(j.blog_url) && j.blog_url !== j.url ? `<div class="faint small">From a Telegram post: <a class="link" href="${esc(j.blog_url)}" target="_blank" rel="noopener">the post with details ↗</a></div>` : ""}${also}${instr(j)}
      <div class="row" style="gap:8px">${url ? `<a class="btn primary lg" href="${esc(url)}" target="_blank" rel="noopener" data-open="${esc(j.uid)}">Open job ${I("external")}</a>` : ""}
        ${url && j.status === "keep" && !app ? `<button class="btn lg" data-autoapply="${esc(j.uid)}" title="Applies in your browser with your logins">${I("bolt")} Apply for me</button>` : ""}
        ${rej ? "" : app ? `<button class="btn good lg" data-notapplied="${esc(j.uid)}">${I("check")} Applied · undo</button>` : `<button class="btn lg" data-applied="${esc(j.uid)}">${I("check")} I applied</button>`}
        ${rej ? "" : `<a class="btn ghost" href="/api/resume/tailored?uid=${encodeURIComponent(j.uid)}" target="_blank" rel="noopener" title="Your resume reordered for this job (facts unchanged). Takes ~15 s the first time.">${I("download")} Tailored resume</a>`}
        <button class="btn ghost" data-visit="${esc(j.uid)}" title="Move out of New without applying">${I("eye")} ${j.visited_at ? "Mark unseen" : "Not for me"}</button>
        ${rej || !app ? "" : `<select class="select sm" data-status="${esc(j.uid)}" style="width:150px">${["applied", "interview", "offer", "rejected"].map((v) => `<option value="${v}" ${v === app.status ? "selected" : ""}>${FP.STATUS[v]}</option>`).join("")}</select>`}</div>
      ${why(j)}${rej ? "" : O().bar(j)}
      <div><div class="seg" role="tablist">${[["desc", "Description"], ["reach", "Reach out"], ["kit", "Apply kit"]].map(([k, l]) => `<button role="tab" class="${tab === k ? "on" : ""}" data-tab="${k}">${l}</button>`).join("")}</div></div>
      <div id="tabBody">${tab === "desc" ? `<div class="desc" data-desc="${esc(j.uid)}">${esc(j.description || (j.lazy_description ? "Loading the full description…" : "No description."))}</div>` : tab === "reach" ? O().html(j) : kitHtml(j)}</div></div>`;
  }
  function select(uid, scroll = true) {
    S.sel = uid; tab = "desc"; store.set("sel", uid);
    $$(".job.sel", listEl).forEach((e) => e.classList.remove("sel")); $(`.job[data-uid="${CSS.escape(uid)}"]`, listEl)?.classList.add("sel");
    if (location.hash !== "#/jobs/" + encodeURIComponent(uid)) history.replaceState(null, "", "#/jobs/" + encodeURIComponent(uid));
    renderDetail(); detEl.scrollTop = 0; if (scroll) $(`.job[data-uid="${CSS.escape(uid)}"]`, listEl)?.scrollIntoView({ block: "nearest" });
  }
  function setTab(t) { tab = t; const j = FP.job(S.sel); if (!j) return; if (t === "reach") O().loadContacts(j.uid); if (t === "kit") loadKit(j.uid, false); renderDetail(); }
  const markApplied = (uid) => { FP.setStatus(uid, "applied"); toast("Marked as applied", { kind: "good", action: { label: "Undo", run: () => undo(uid) } }); };
  const undo = async (uid) => { if (FP.job(uid)?.application) await FP.setStatus(uid, ""); if (!FP.job(uid)?.visited_at) await FP.setVisited([uid], true); };

  /* ---------------------------------------------------------------- mount */
  FP.views.jobs = {
    full: true,
    async mount(el, params) {
      root = el; S = defaults(); pageN = PAGE;
      root.innerHTML = `<div class="jobs"><section class="jlist"><div class="jtop">
        <div class="row nowrap"><div class="search grow"><svg class="icon" viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg><input class="input" id="q" placeholder="Search title, company, skill" autocomplete="off" spellcheck="false"><span class="kbd">/</span></div>
          <div class="menu"><button class="btn sm" id="fbtn">${I("filter", "sm")} Filters <span class="count chip on" id="fcount" hidden style="height:18px;padding:0 6px"></span></button>
            <div class="menu-panel" id="fmenu" hidden style="width:300px;padding:16px;right:0"><div class="col" style="gap:14px">
              <div><div class="up" style="margin-bottom:8px">Board</div><div class="row" id="srcs" style="gap:6px"></div></div>
              <label class="check"><input type="checkbox" id="fe"><span>Easy Apply only</span></label><label class="check"><input type="checkbox" id="fs"><span>Strong skill fit only</span></label>
              <label class="field"><span>Posted within</span><select class="select sm" id="daysSel"><option value="">Any time</option><option value="1">Last 24 hours</option><option value="3">Last 3 days</option><option value="7">Last 7 days</option></select></label>
              <label class="field"><span>Sort by</span><select class="select sm" id="sortSel"><option value="newest">Newest posting</option><option value="found">Recently found</option><option value="fit">Best fit</option></select></label>
              <label class="check"><input type="checkbox" id="hp"><span>Include jobs the AI hasn't rated yet</span></label><label class="check"><input type="checkbox" id="hr"><span>Include filtered-out jobs <span class="faint" id="rc"></span></span></label>
              <div class="row"><button class="btn sm" id="markAll">Move all shown out of New</button><button class="btn ghost sm" data-reset>Clear</button></div></div></div></div></div>
        <div class="seg" id="views" style="align-self:flex-start"></div></div>
        <div class="jmeta" id="meta"></div><div class="jscroll" id="list"></div></section><section class="jdetail" id="detail"></section></div>`;
      listEl = $("#list", root); detEl = $("#detail", root);
      if (params?.[0] && FP.job(params[0])) { S.sel = params[0]; const j = FP.job(params[0]); if (j.application && S.view === "new") S.view = "all"; else if (S.view === "new" && !isNew(j)) S.view = "all"; }
      rerender(); renderDetail(); if (S.sel) $(`.job[data-uid="${CSS.escape(S.sel)}"]`, listEl)?.scrollIntoView({ block: "center" });
      $("#sortSel", root).value = S.sort; $("#daysSel", root).value = S.days; const rc = FP.data.meta.total_rejected; $("#rc", root).textContent = rc ? `(${n(rc)})` : "";
      $("#q", root).oninput = (e) => { S.q = e.target.value; pageN = PAGE; rerender(); };
      $("#fbtn", root).onclick = (e) => { e.stopPropagation(); $("#fmenu", root).hidden = !$("#fmenu", root).hidden; };
      const closeMenu = (e) => { if (!e.target.closest(".menu")) $("#fmenu", root) && ($("#fmenu", root).hidden = true); }; document.addEventListener("click", closeMenu); offs.push(() => document.removeEventListener("click", closeMenu));
      const chg = (id, fn) => ($(id, root).onchange = (e) => { fn(e.target); pageN = PAGE; rerender(); });
      chg("#sortSel", (t) => { S.sort = t.value; store.set("jobs.sort", S.sort); }); chg("#daysSel", (t) => { S.days = t.value; store.set("jobs.days", S.days); });
      chg("#fe", (t) => (S.easy = t.checked)); chg("#fs", (t) => (S.strong = t.checked)); chg("#hp", (t) => (S.pending = t.checked));
      $("#hr", root).onchange = async (e) => { S.rejected = e.target.checked; if (S.rejected && !FP.data.rejected) { toast("Loading filtered-out jobs…", { ms: 2500 }); try { await FP.loadRejected(); } catch (x) { toast(x.message, { kind: "bad" }); } } rerender(); };
      $("#markAll", root).onclick = () => { const u = shown.filter(isNew).map((j) => j.uid); if (!u.length) return toast("Nothing to move."); FP.setVisited(u, true); toast(`Moved ${n(u.length)} out of New`, { kind: "good", action: { label: "Undo", run: () => FP.setVisited(u, false) } }); };
      $("#views", root).onclick = (e) => { const b = e.target.closest("[data-view]"); if (b) { S.view = b.dataset.view; store.set("jobs.view", S.view); pageN = PAGE; rerender(); } };
      $("#srcs", root).onclick = (e) => { const b = e.target.closest("[data-src]"); if (!b) return; const s = b.dataset.src; S.sources = S.sources.includes(s) ? S.sources.filter((x) => x !== s) : [...S.sources, s]; rerender(); };
      root.addEventListener("click", (e) => { if (e.target.closest("[data-reset]")) { S = { ...defaults(), sel: S.sel, view: "all", days: "", sort: "newest" }; $("#q", root).value = ""; ["fe", "fs", "hp", "hr"].forEach((i) => ($("#" + i, root).checked = false)); $("#daysSel", root).value = ""; rerender(); } });
      listEl.onclick = (e) => { if (e.target.closest("[data-more]")) { pageN += PAGE; return renderList(true); } const it = e.target.closest("[data-uid]"); if (it) select(it.dataset.uid, false); };
      listEl.onscroll = () => { if (shown.length > pageN && listEl.scrollTop + listEl.clientHeight > listEl.scrollHeight - 500) { pageN += PAGE; renderList(true); } };
      detEl.onclick = async (e) => {
        const t = (s) => e.target.closest(s);
        if (t("[data-back]")) { S.sel = null; document.body.classList.remove("show-detail"); renderList(true); history.replaceState(null, "", "#/jobs"); return; }
        const op = t("[data-open]"); if (op) { const j = FP.job(op.dataset.open); if (j && !j.visited_at) setTimeout(() => FP.setVisited([j.uid], true), 0); return; }
        const a = t("[data-applied]"); if (a) return markApplied(a.dataset.applied); const u = t("[data-notapplied]"); if (u) return undo(u.dataset.notapplied);
        const v = t("[data-visit]"); if (v) { const j = FP.job(v.dataset.visit); return FP.setVisited([j.uid], !j.visited_at); }
        const tb = t("[data-tab]"); if (tb) return setTab(tb.dataset.tab);
        const rf = t("[data-refresh]"); if (rf) return O().loadContacts(rf.dataset.refresh, true);
        const kb = t("[data-kit]"); if (kb) return loadKit(kb.dataset.kit, true);
        const aa = t("[data-autoapply]"); if (aa) return FP.startAutoApply([aa.dataset.autoapply]);
      };
      detEl.onchange = (e) => { const s = e.target.closest("[data-status]"); if (s) FP.setStatus(s.dataset.status, s.value); };
      offs.push(bus.on("jobs", (d) => { if (!root.isConnected) return; counts(); renderList(true); if ((S.sel && d?.uids?.includes?.(S.sel)) || d?.reason === "outreach") renderDetail(); }));
      offs.push(bus.on("detail-refresh", (uid) => { if (root.isConnected && S.sel === uid) { const sc = detEl.scrollTop; renderDetail(); detEl.scrollTop = sc; } }));
      const key = (e) => {
        if (!root.isConnected || e.ctrlKey || e.metaKey || e.altKey) return; const typing = e.target.matches("input, select, textarea");
        if (e.key === "/" && !typing) { e.preventDefault(); $("#q", root).focus(); return; } if (typing) { if (e.key === "Escape") e.target.blur(); return; }
        if (e.key === "Escape" && S.sel) { S.sel = null; renderList(true); renderDetail(); return; }
        const i = shown.findIndex((j) => j.uid === S.sel);
        if (e.key === "j" || e.key === "k") { const nx = shown[Math.max(0, Math.min(shown.length - 1, i + (e.key === "j" ? 1 : -1)))]; if (nx) { if (shown.indexOf(nx) >= pageN - 2) { pageN += PAGE; renderList(true); } select(nx.uid); } }
        else if (S.sel && e.key === "o") $("[data-open]", detEl)?.click(); else if (S.sel && e.key === "a") markApplied(S.sel); else if (S.sel && e.key === "v") { const j = FP.job(S.sel); FP.setVisited([j.uid], !j.visited_at); }
      };
      document.addEventListener("keydown", key); offs.push(() => document.removeEventListener("keydown", key));
    },
    update(params) { if (params?.[0] && FP.job(params[0]) && params[0] !== S.sel) select(params[0]); },
    unmount() { offs.forEach((f) => f()); offs = []; document.body.classList.remove("show-detail"); },
  };
})();
