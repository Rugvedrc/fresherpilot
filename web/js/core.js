/* FresherPilot core: helpers, icons, api, data layer, live telemetry, router, palette, toasts, shell. */
(() => {
  "use strict";
  const FP = (window.FP = { views: {}, data: { jobs: [], by: new Map, meta: {}, rejected: null, me: null, profile: null, loaded: false }, live: { ok: null, latency: null, status: null, pipeline: null, apply: null, at: 0 }, feed: [] });
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const safeUrl = (u) => (/^https?:\/\//i.test(u || "") ? u : "");
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const n = (x) => Number(x || 0).toLocaleString();
  const store = {
    get(k, d = null) { try { const v = localStorage.getItem("fp." + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem("fp." + k, JSON.stringify(v)); } catch {} },
  };
  const bus = (() => { const m = {}; return { on(e, f) { (m[e] ||= new Set()).add(f); return () => m[e].delete(f); }, emit(e, d) { (m[e] || []).forEach((f) => { try { f(d); } catch (x) { console.error(x); } }); } }; })();
  Object.assign(FP, { $, $$, esc, safeUrl, sleep, n, store, bus });

  /* ---------------------------------------------------------------- icons */
  const P = {
    home: '<path d="M3 11.5 12 4l9 7.5"/><path d="M5 10v10h14V10"/>', briefcase: '<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M9 7V5a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2M3 13h18"/>',
    bolt: '<path d="M13 2 3 14h9l-1 8 10-12h-9z"/>', activity: '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>', user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    settings: '<path d="M4 6h10M18 6h2M4 12h2M10 12h10M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="8" cy="12" r="2"/><circle cx="18" cy="18" r="2"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>', check: '<path d="m5 12 5 5L20 7"/>', x: '<path d="M6 6l12 12M18 6 6 18"/>',
    external: '<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>', mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
    phone: '<path d="M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 3 6a2 2 0 0 1 2-2"/>', copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a1 1 0 0 1 1-1h10"/>',
    globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>', back: '<path d="m15 5-7 7 7 7"/>', refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>', moon: '<path d="M20 14.5A8 8 0 0 1 9.5 4 8 8 0 1 0 20 14.5z"/>',
    alert: '<path d="M12 3 2 20h20z"/><path d="M12 10v5M12 18h.01"/>', info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>', play: '<path d="M7 4v16l13-8z"/>', pause: '<path d="M8 5v14M16 5v14"/>',
    stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>', send: '<path d="m22 2-11 11M22 2l-7 20-4-9-9-4z"/>', building: '<rect x="5" y="3" width="14" height="18" rx="1"/><path d="M9 7h2M13 7h2M9 11h2M13 11h2M9 15h2M13 15h2"/>',
    cpu: '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>', database: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>',
    cloud: '<path d="M7 18a4 4 0 0 1-.6-7.96A6 6 0 0 1 18 9a4.5 4.5 0 0 1 0 9z"/>', sparkle: '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/>',
    filter: '<path d="M3 5h18l-7 8v6l-4-2v-4z"/>', clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>', target: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/>',
    layers: '<path d="m12 3 9 5-9 5-9-5z"/><path d="m3 13 9 5 9-5"/>', eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>', download: '<path d="M12 3v12m0 0-4-4m4 4 4-4M4 20h16"/>',
    trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>', plus: '<path d="M12 5v14M5 12h14"/>', lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
    bell: '<path d="M6 16V11a6 6 0 0 1 12 0v5l2 2H4z"/><path d="M10 21h4"/>', shield: '<path d="M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6z"/>', link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
    file: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/>', logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>',
    pin: '<path d="M12 21s7-6.2 7-12a7 7 0 0 0-14 0c0 5.8 7 12 7 12z"/><circle cx="12" cy="9" r="2.5"/>', hand: '<path d="M8 13V5a1.5 1.5 0 0 1 3 0v6M11 10V4a1.5 1.5 0 0 1 3 0v7M14 11V6a1.5 1.5 0 0 1 3 0v8a6 6 0 0 1-6 6h-1a6 6 0 0 1-5-3l-2-4a1.5 1.5 0 0 1 2.5-1.5L8 14"/>',
    skip: '<path d="m5 4 10 8-10 8zM19 5v14"/>', radar: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4.5"/><path d="M12 12 18 6"/>', funnel: '<path d="M3 4h18l-7 9v6l-4 2v-8z"/>', inbox: '<path d="M3 13h5l1 3h6l1-3h5M5 13l2-8h10l2 8v6H5z"/>',
    star: '<path d="m12 3 2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9z"/>', command: '<path d="M9 9V6a3 3 0 1 0-3 3h12a3 3 0 1 0-3-3v12a3 3 0 1 0 3-3H6a3 3 0 1 0 3 3z"/>',
  };
  const I = (name, cls = "") => `<svg class="icon ${cls}" viewBox="0 0 24 24" aria-hidden="true">${P[name] || ""}</svg>`;
  Object.assign(FP, { I });

  /* ---------------------------------------------------------------- formatting */
  const agoText = (secs) => {
    const m = Math.max(0, secs) / 60;
    if (m < 1) return "just now"; if (m < 60) return `${Math.round(m)}m ago`;
    if (m < 36 * 60) return `${Math.round(m / 60)}h ago`; return `${Math.round(m / 1440)}d ago`;
  };
  const when = (iso) => { const t = Date.parse(iso || ""); return isNaN(t) ? "–" : agoText((Date.now() - t) / 1000); };
  const clock = (iso) => { const d = iso ? new Date(iso) : new Date(); return isNaN(d) ? "" : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }); };
  const fmtDur = (s) => { s = Math.max(0, Math.round(s)); return s < 60 ? `${s}s` : s < 3600 ? `${Math.round(s / 60)} min` : `${Math.floor(s / 3600)}h ${Math.round((s % 3600) / 60)}m`; };
  const postedLabel = (job) => {
    const p = String(job.posted || "");
    if (p.includes("T") && !p.includes("T00:00:00")) { const t = Date.parse(p); if (!isNaN(t)) return agoText((Date.now() - t) / 1000); }
    if (job.posted_within_min && job.first_seen) {
      const age = (Date.now() - Date.parse(job.first_seen)) / 1000 + job.posted_within_min * 60;
      if (!isNaN(age) && age < 36 * 3600) return "< " + agoText(age).replace(" ago", "") + " ago";
    }
    const d = job.posted_days;
    if (d === null || d === undefined || d === "") return job.posted || "";
    return +d === 0 ? "Today" : +d === 1 ? "1 day ago" : `${d} days ago`;
  };
  const hue = (s) => { let h = 0; for (const c of String(s || "?")) h = (h * 31 + c.charCodeAt(0)) % 360; return h; };
  const avatar = (name, cls = "") => {
    const t = String(name || "?").trim(); const h = hue(t);
    const ch = (t.match(/[A-Za-z0-9]/) || ["?"])[0].toUpperCase();
    return `<div class="avatar ${cls}" style="background:linear-gradient(135deg,hsl(${h} 70% 56%),hsl(${(h + 40) % 360} 75% 46%))">${esc(ch)}</div>`;
  };
  const countUp = (el, to, ms = 700) => {
    if (!el) return; const from = +el.dataset.v || 0; el.dataset.v = to;
    if (from === to || matchMedia("(prefers-reduced-motion: reduce)").matches) { el.textContent = n(to); return; }
    const t0 = performance.now();
    const step = (t) => { const k = Math.min(1, (t - t0) / ms); const e = 1 - Math.pow(1 - k, 3); el.textContent = n(Math.round(from + (to - from) * e)); if (k < 1) requestAnimationFrame(step); };
    requestAnimationFrame(step);
  };
  Object.assign(FP, { agoText, when, clock, fmtDur, postedLabel, avatar, countUp, hue });
  FP.CATEGORY = { internship: "Internship", not_full_time: "Not full-time", too_senior: "Too senior", needs_postgrad: "Needs Master's/PhD", needs_experience: "Needs 1+ years", non_developer: "Not a developer role", non_software_engineering: "Non-software eng.", off_stack: "Different stack", too_old: "Posted > 3 days ago", other_city: "Other city", other: "Not relevant" };
  FP.STATUS = { applied: "Applied", interview: "Interview", offer: "Offer", rejected: "Not selected" };

  /* ---------------------------------------------------------------- api */
  let inflight = 0;
  const topload = () => { const b = $("#topload"); if (b) b.classList.toggle("on", inflight > 0); };
  async function api(path, opts = {}) {
    const { json, raw, quiet, ...rest } = opts;
    const init = { ...rest, headers: { ...(rest.headers || {}) } };
    if (json !== undefined) { init.method = init.method || "POST"; init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(json); }
    if (!quiet) { inflight++; topload(); }
    const t0 = performance.now();
    try {
      const res = await fetch(path, init);
      FP.live.latency = Math.round(performance.now() - t0);
      if (res.status === 401 && !path.includes("/api/auth")) { location.href = "/login"; throw new Error("Signed out"); }
      if (raw) return res;
      const data = await res.json().catch(() => ({}));
      if (!res.ok) { const e = new Error(data.detail || data.error || `Server error ${res.status}`); e.status = res.status; e.data = data; throw e; }
      return data;
    } finally { if (!quiet) { inflight--; topload(); } }
  }
  FP.api = api;

  /* ---------------------------------------------------------------- toast */
  function toast(msg, o = {}) {
    const kind = o.kind || "", ms = o.ms ?? 4200; const box = $("#toasts"); if (!box) return;
    const el = document.createElement("div"); el.className = `toast ${kind}`;
    el.innerHTML = `${I(kind === "good" ? "check" : kind === "bad" ? "alert" : kind === "warn" ? "alert" : "info", "k")}<div class="grow">${esc(msg)}</div>${o.action ? `<button class="btn sm" data-a>${esc(o.action.label)}</button>` : ""}`;
    const kill = () => { el.classList.add("out"); setTimeout(() => el.remove(), 220); };
    el.querySelector("[data-a]")?.addEventListener("click", () => { o.action.run(); kill(); });
    box.appendChild(el); while (box.children.length > 3) box.firstChild.remove();
    if (ms) setTimeout(kill, ms); return kill;
  }
  FP.toast = toast;

  /* ---------------------------------------------------------------- extension bridge */
  FP.hasExtension = () => !!document.documentElement.dataset.jobfinderExtension;
  FP.toExtension = (message, timeout = 10000) => new Promise((resolve, reject) => {
    const id = Math.random().toString(36).slice(2);
    const on = (e) => { if (e.source !== window || !e.data || e.data.__jf !== "from-extension" || e.data.id !== id) return; window.removeEventListener("message", on); const r = e.data.response; r && r.ok ? resolve(r.data) : reject(new Error((r && r.error) || "Extension didn't answer")); };
    window.addEventListener("message", on); window.postMessage({ __jf: "to-extension", id, message }, "*");
    setTimeout(() => { window.removeEventListener("message", on); reject(new Error("The extension didn't answer. Reload it in chrome://extensions, then refresh.")); }, timeout);
  });

  /* ---------------------------------------------------------------- data layer */
  const D = FP.data;
  const index = () => { D.by = new Map(D.jobs.map((j) => [j.uid, j])); };
  async function readStream(res, onBytes) {
    if (!res.body || !res.body.getReader) return res.json();
    const reader = res.body.getReader(); const dec = new TextDecoder(); let text = "", bytes = 0;
    for (;;) { const { done, value } = await reader.read(); if (done) break; bytes += value.length; text += dec.decode(value, { stream: true }); onBytes && onBytes(bytes); }
    return JSON.parse(text + dec.decode());
  }
  let jobsLoad = null;
  FP.loadJobs = (onBytes) => jobsLoad || (jobsLoad = (async () => {
    try {
      const res = await api("/api/jobs?slim=true&rejected=false", { raw: true, quiet: !!D.loaded });
      if (!res.ok) throw new Error(`Server error ${res.status}`);
      const data = await readStream(res, onBytes);
      D.meta = { ...data, jobs: undefined }; D.jobs = data.jobs || []; D.loaded = true; index();
      if (D.rejected) D.jobs = D.jobs.concat(D.rejected), index();
      bus.emit("jobs", { reason: "load" }); return D;
    } finally { jobsLoad = null; }
  })());
  FP.loadRejected = async () => {
    if (D.rejected) return;
    const res = await api("/api/jobs?slim=true", { raw: true });
    const data = await readStream(res);
    D.rejected = (data.jobs || []).filter((j) => j.status === "reject");
    D.meta = { ...D.meta, total_rejected: data.total_rejected, rejected_by_category: data.rejected_by_category };
    D.jobs = D.jobs.concat(D.rejected); index(); bus.emit("jobs", { reason: "rejected" });
  };
  FP.job = (uid) => D.by.get(uid);
  FP.newCount = () => D.jobs.filter((j) => j.status !== "reject" && !j.visited_at).length;
  FP.setVisited = async (uids, v) => {
    const stamp = v ? new Date().toISOString() : null; const set = new Set(uids);
    for (const j of D.jobs) if (set.has(j.uid)) j.visited_at = stamp;
    bus.emit("jobs", { reason: "visited", uids });
    try { await api("/api/visited", { json: { uids, visited: v }, quiet: true }); } catch (e) { toast("Couldn't save that: " + e.message, { kind: "bad" }); }
  };
  FP.setStatus = async (uid, status) => {
    const j = FP.job(uid);
    if (j) { j.application = status ? { ...(j.application || {}), status } : null; if (status) j.visited_at = j.visited_at || new Date().toISOString(); bus.emit("jobs", { reason: "status", uids: [uid] }); }
    try { await api("/api/application", { json: { uid, status: status || null }, quiet: true }); bus.emit("dash-stale"); } catch (e) { toast("Couldn't save the status: " + e.message, { kind: "bad" }); }
  };

  /* ---------------------------------------------------------------- live telemetry */
  const L = FP.live;
  const feed = (kind, icon, text, sub = "") => {
    FP.feed.unshift({ at: new Date().toISOString(), kind, icon, text, sub, id: Math.random() });
    if (FP.feed.length > 250) FP.feed.length = 250; bus.emit("feed");
  };
  FP.feedAdd = feed;
  const BOARD = { linkedin: "LinkedIn", indeed: "Indeed", internshala: "Internshala", wellfound: "Wellfound", telegram: "Telegram", careers: "Company pages", naukri: "Naukri" };
  FP.BOARD = BOARD;
  let prev = {}, polling = false, failStreak = 0, lastJobsRefresh = 0;
  async function pollOnce() {
    const t0 = performance.now();
    try {
      const all = await api("/api/live", { quiet: true });   // one request instead of three
      const { status, pipeline, apply } = all;
      L.latency = Math.round(performance.now() - t0); L.status = status; L.pipeline = pipeline; L.apply = apply; L.system = all.system; L.at = Date.now();
      if (L.ok === false) feed("good", "check", "Backend reconnected", `${L.latency} ms`);
      L.ok = true; failStreak = 0; diff(status, pipeline, apply); bus.emit("live", L);
    } catch (e) {
      failStreak++; if (failStreak >= 2 && L.ok !== false) { L.ok = false; feed("bad", "alert", "Lost contact with the backend", "retrying…"); bus.emit("live", L); }
    }
  }
  function diff(st, pl, ap) {
    const live = st.live || {}, boards = live.boards || {};
    const busy = new Set(live.busy || []);
    for (const b of Object.keys({ ...boards })) {
      const was = prev.busy?.has(b), is = busy.has(b);
      if (is && !was) feed("accent", "radar", `Reading ${BOARD[b] || b}…`);
      if (!is && was) { const r = boards[b] || {}; feed(r.error ? "warn" : "good", r.error ? "alert" : "check", `${BOARD[b] || b}: ${r.added ? r.added + " new job" + (r.added === 1 ? "" : "s") : "nothing new"}`, r.error ? String(r.error).slice(0, 90) : ""); }
    }
    const rate = pl.rate || {};
    if (rate.running && !prev.rateRunning) feed("accent", "cpu", "AI rating started", rate.total ? `${n(rate.total)} jobs queued` : "");
    if (rate.running && rate.done - (prev.rateLogged || 0) >= 25) { feed("info", "cpu", `AI rated ${n(rate.done)} of ${n(rate.total)}`); prev.rateLogged = rate.done; }
    if (!rate.running && prev.rateRunning) { feed("good", "check", "AI rating finished", prev.rateTotal ? `${n(prev.rateTotal)} jobs checked` : ""); prev.rateLogged = 0; }
    if (rate.error && rate.error !== prev.rateError) feed("warn", "alert", "AI check problem", String(rate.error).slice(0, 110));
    if (st.fetch?.running && !prev.fetching) feed("accent", "refresh", "Fetch started", "reading every board");
    if (!st.fetch?.running && prev.fetching && !(live.busy || []).length) feed("good", "check", "Fetch finished");
    const a = ap || {};
    const seen = prev.applyLog || new Set();
    (a.log || []).slice(-30).forEach((e) => {
      const k = e.at + e.event + (e.uid || ""); if (seen.has(k) || !prev.applyInit) { seen.add(k); return; } seen.add(k);
      if (e.event === "job_start") return;
      const map = { applied: ["good", "check", "Applied"], emailed: ["good", "mail", "Emailed"], skipped: ["", "skip", "Skipped"], failed: ["bad", "alert", "Failed"], parked: ["warn", "hand", "Needs you"], waiting: ["warn", "hand", "Needs you"], start: ["accent", "bolt", "Auto-apply started"], finished: ["good", "check", "Auto-apply finished"] };
      const m = map[e.event]; if (m) feed(m[0], m[1], `${m[2]}${e.title ? ": " + e.title : ""}${e.company ? " · " + e.company : ""}`, (e.detail || "").slice(0, 100));
    });
    prev.applyLog = seen; prev.applyInit = true;
    prev.busy = busy; prev.rateRunning = !!rate.running; prev.rateTotal = rate.total || prev.rateTotal; prev.rateError = rate.error; prev.fetching = !!st.fetch?.running;
    const active = prev.fetching || busy.size || rate.running || a.running;
    const progressed = rate.running && rate.done !== prev.lastDone;
    const justEnded = (prev.wasActive && !active) || (prev.wasFetch && !prev.fetching);
    prev.lastDone = rate.done; prev.wasActive = !!active; prev.wasFetch = prev.fetching;
    if (D.loaded && (justEnded || ((progressed || prev.fetching || busy.size) && Date.now() - lastJobsRefresh > 9000))) {
      lastJobsRefresh = Date.now(); const before = D.jobs.length;
      FP.loadJobs().then(() => { const d = D.jobs.length - before; if (d > 0) feed("good", "inbox", `${n(d)} new job${d === 1 ? "" : "s"} added to your list`); }).catch(() => {});
    }
  }
  FP.startPolling = () => {
    if (polling) return; polling = true;
    const loop = async () => { if (!document.hidden) await pollOnce(); const act = L.status?.running || L.apply?.running || (L.status?.live?.busy || []).length; setTimeout(loop, document.hidden ? 8000 : act ? 1800 : 4000); };
    loop(); document.addEventListener("visibilitychange", () => !document.hidden && pollOnce());
  };
  FP.isBusy = () => !!(L.status?.fetch?.running || (L.status?.live?.busy || []).length);

  /* ---------------------------------------------------------------- fetch (button + floating panel) */
  FP.startFetch = async (range) => {
    range = range || store.get("range", "latest"); store.set("range", range);
    try { await api(`/api/fetch?hours=${encodeURIComponent(range)}`, { method: "POST" }); feed("accent", "refresh", "Fetch requested", range === "latest" ? "since the last fetch" : range === "all" ? "everything from the last 7 days" : `last ${range} h`); toast("Fetching new jobs…", { kind: "good", ms: 2500 }); pollOnce(); }
    catch (e) { if (e.status === 409) toast("A fetch is already running."); else toast(e.message, { kind: "bad" }); }
  };
  FP.pollNow = pollOnce;
  FP.BOARD = BOARD;
})();
