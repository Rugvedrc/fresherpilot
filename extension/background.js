// FresherPilot extension background worker:
//  - form filling (popup button / Alt+Shift+F)
//  - auto-apply runner: opens jobs in YOUR browser (your logins), asks the app's AI what to press
//    next (Vimium-style hint keys), fills forms, and pauses for you when a site needs sign-in etc.

const DEFAULT_SERVER = "http://localhost:8000";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const rand = ([a, b]) => (a + Math.random() * (b - a)) * 1000;

async function serverUrl() {
  const { server } = await chrome.storage.local.get("server");
  return (server || DEFAULT_SERVER).replace(/\/+$/, "");
}

// The app-page bridge (bridge.js) is built in for localhost. For the app at another address (e.g.
// your Cloudflare Tunnel URL, set in the popup) it is registered for that address here.
async function syncBridge() {
  let u;
  try {
    u = new URL(await serverUrl());
  } catch {
    return;
  }
  await chrome.scripting.unregisterContentScripts({ ids: ["jf-bridge-remote"] }).catch(() => {});
  if (/^(localhost|127\.0\.0\.1)$/.test(u.hostname)) return;
  await chrome.scripting
    .registerContentScripts([{ id: "jf-bridge-remote", matches: [`${u.protocol}//${u.hostname}/*`], js: ["bridge.js"],
      runAt: "document_start", persistAcrossSessions: true }])
    .catch((e) => console.warn("FresherPilot bridge:", e));
}
chrome.runtime.onInstalled.addListener(syncBridge);
chrome.runtime.onStartup.addListener(syncBridge);
chrome.storage.onChanged.addListener((changes) => { if (changes.server) syncBridge(); });

async function authHeader() {
  const { token } = await chrome.storage.local.get("token");
  return token ? { "X-JF-Token": token } : {};
}

// The app's login sessions live in memory, so a restart makes the saved token stale.
// Get a fresh one from the browser's own app login (cookie) when that happens.
async function refreshToken() {
  const res = await fetch(`${await serverUrl()}/api/me`, { credentials: "include" }).catch(() => null);
  const me = res && res.ok ? await res.json().catch(() => null) : null;
  if (!me?.extension_token) return false;
  await chrome.storage.local.set({ token: me.extension_token });
  return true;
}

async function authFetch(path, options = {}) {
  const go = async () =>
    fetch(`${await serverUrl()}${path}`, { ...options, headers: { ...(await authHeader()), ...(options.headers || {}) } });
  let res;
  try {
    res = await go();
  } catch {
    throw new Error(`Can't reach the FresherPilot app at ${await serverUrl()}. Start it with python main.py.`);
  }
  if (res.status === 401 && (await refreshToken())) res = await go();
  if (res.status === 401) throw new Error(`Sign in to the FresherPilot app (open ${await serverUrl()} and log in), then try again.`);
  return res;
}

async function api(path, options = {}) {
  const res = await authFetch(path, { ...options, headers: { "Content-Type": "application/json", ...(options.headers || {}) } });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `FresherPilot app error ${res.status}`);
  return data;
}

async function resumeBase64(uid, path = "/api/resume") {
  // With the job's uid the app returns that job's tailored resume when the switch is on (else the master resume).
  const res = await authFetch(path + (uid ? `?uid=${encodeURIComponent(uid)}` : ""));
  if (!res.ok) throw new Error("Could not load resume from the FresherPilot app");
  const name = (res.headers.get("content-disposition") || "").match(/filename="?([^"]+)"?/)?.[1] || "resume.pdf";
  const bytes = new Uint8Array(await res.arrayBuffer());
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return { name, type: "application/pdf", base64: btoa(binary), tailored: res.headers.get("x-fp-tailored") === "1" };
}

// LinkedIn Easy Apply's resume step lists the resumes stored on the account and has NO file field: "Upload resume" creates a hidden
// <input type=file> and calls its click() (= the OS file picker, which automation cannot use). In the PAGE's own world we catch that
// one click and hand the input this job's tailored PDF instead (Nov 26: LinkedIn jobs went out with an old stored resume).
async function linkedinUploadResume(tabId, uid, kind = "resume") {
  const cover = kind === "cover";
  const file = await resumeBase64(uid, cover ? "/api/cover_letter" : "/api/resume").catch(() => null);
  if (!file) return cover ? "no cover letter from the app" : "no resume from the app";
  if (!file.tailored) return "no tailored resume (kept LinkedIn's)";
  const count = cover
    ? () => inTab(tabId, (n) => ((document.querySelector("dialog[open], [role=dialog]")?.innerText || "").includes(n.replace(/\.pdf$/i, "")) ? 1 : 0), [file.name]).catch(() => 0)
    : () => inTab(tabId, () => document.querySelectorAll('dialog[open] input[type=radio], [role=dialog] input[type=radio]').length).catch(() => 0);
  const before = await count();
  const [{ result } = {}] = await chrome.scripting.executeScript({
    target: { tabId }, world: "MAIN", args: [file.base64, file.name, cover ? "^upload cover letter$" : "^upload resume$"],
    func: (b64, name, btnRe) => {
      const btn = [...document.querySelectorAll("dialog[open] button, [role=dialog] button")].find((b) => new RegExp(btnRe, "i").test(b.innerText.trim()));
      if (!btn) return "no upload button";
      const orig = HTMLInputElement.prototype.click;
      let used = false;
      HTMLInputElement.prototype.click = function () {
        if (this.type !== "file" || used) return orig.call(this);
        used = true;
        const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
        const dt = new DataTransfer();
        dt.items.add(new File([bytes], name, { type: "application/pdf" }));
        this.files = dt.files;
        this.dispatchEvent(new Event("input", { bubbles: true }));
        this.dispatchEvent(new Event("change", { bubbles: true }));
      };
      try { btn.click(); } finally { setTimeout(() => { HTMLInputElement.prototype.click = orig; }, 1500); }
      return used ? "handed over" : "picker not opened";
    },
  }).catch((e) => [{ result: "error: " + (e.message || e) }]);
  if (result !== "handed over") return result;
  for (let i = 0; i < 12; i++) {   // LinkedIn uploads it and adds it to the list, selected
    await sleep(700);
    if ((await count()) > before) return cover ? "cover letter uploaded" : "tailored resume uploaded";
  }
  return "upload not confirmed";
}

// ---------------------------------------------------------------- manual fill (popup / shortcut)

async function fillTab(tabId, overwrite) {
  // Every frame (forms are often in an iframe); if some frame refuses injection, fall back to the page itself.
  let target = { tabId, allFrames: true };
  try {
    await chrome.scripting.executeScript({ target, files: ["content.js"] });
  } catch (e) {
    target = { tabId };
    await chrome.scripting.executeScript({ target, files: ["content.js"] });
  }
  const results = await chrome.scripting.executeScript({
    target,
    func: (ow) => (window.__jobFinderFill ? window.__jobFinderFill(ow) : null),
    args: [!!overwrite],
  });
  const summary = { found: 0, filled: 0, review: 0, files: 0, already: 0, job: null, errors: [], missing_profile: [] };
  for (const r of results) {
    const v = r.result;
    if (!v) continue;
    summary.found += v.found || 0;
    summary.filled += v.filled || 0;
    summary.review += v.review || 0;
    summary.files += v.files || 0;
    summary.already += v.already || 0;
    summary.job = summary.job || v.job;
    if (v.error) summary.errors.push(v.error);
    if (v.missing_profile?.length) summary.missing_profile = v.missing_profile;
  }
  return summary;
}

// ---------------------------------------------------------------- auto-apply runner

const applyingTab = {}; // tabId -> job uid (so form answers use the right job)
let running = false;

// Job id carried by the links we hand out (Telegram buttons, the app's "Open on..." link, auto-apply tabs):
//   ...?utm_source=fresherpilot&utm_medium=alert&fp_job=<uid>
// The tab remembers it (tab id survives redirects, e.g. LinkedIn -> "Apply on company website" -> the ATS), a tab
// opened from it inherits it, and the autofill sends it as the job id. Kept in session storage: the worker sleeps.
const tabJob = {};  // tabId -> uid
let tabJobLoaded = null;
const loadTabJobs = () => (tabJobLoaded ||= chrome.storage.session.get("tabJob").then((r) => Object.assign(tabJob, r.tabJob || {})).catch(() => null));
const saveTabJobs = () => chrome.storage.session.set({ tabJob }).catch(() => null);
function fpJobIn(url) {
  try { return new URL(url).searchParams.get("fp_job") || ""; } catch { return ""; }
}
function fpTag(url, uid) {  // the same tag the app and the Telegram buttons add
  try {
    const u = new URL(url);
    if (!/^https?:$/.test(u.protocol) || u.searchParams.has("fp_job") || !uid) return url;
    u.searchParams.set("utm_source", "fresherpilot"); u.searchParams.set("utm_medium", "alert"); u.searchParams.set("fp_job", uid);
    return u.toString();
  } catch { return url; }
}
async function rememberTabJob(tabId, uid) {
  await loadTabJobs();
  if (tabJob[tabId] !== uid) { tabJob[tabId] = uid; saveTabJobs(); }
}
chrome.tabs.onUpdated.addListener((tabId, info, tab) => {
  const uid = fpJobIn(info.url || "");
  if (uid) rememberTabJob(tabId, uid);
});
chrome.tabs.onRemoved.addListener(async (tabId) => {
  await loadTabJobs();
  if (tabId in tabJob) { delete tabJob[tabId]; saveTabJobs(); }
});

// A popup or new tab opened by a job's tab (e.g. "Apply on company site") belongs to the same job.
chrome.tabs.onCreated.addListener(async (tab) => {
  await loadTabJobs();
  const uid = (tab.openerTabId && (applyingTab[tab.openerTabId] || tabJob[tab.openerTabId])) || fpJobIn(tab.pendingUrl || tab.url || "");
  if (uid) { applyingTab[tab.id] = uid; rememberTabJob(tab.id, uid); }
});

// Every call into the page has a time limit (Dec 4, KPIT: after the eyes clicked a link the page blocked, executeScript never returned and
// the job froze with no step for 6 minutes). A page that does not answer in 120 s counts as a page error ("frame busy"): the job loop's
// reload handling looks again, and after 3 such errors moves on.
const IN_TAB_MS = 120000;   // the filler waits for AI answers inside the page (can take ~60-90 s when keys fall back)
function withLimit(promise, ms, what) {
  let t;
  return Promise.race([promise, new Promise((_, rej) => { t = setTimeout(() => rej(new Error(`frame busy: the page did not answer in ${Math.round(ms / 1000)} s (${what})`)), ms); })])
    .finally(() => clearTimeout(t));
}
async function inTab(tabId, func, args = []) {
  const [res] = await withLimit(chrome.scripting.executeScript({ target: { tabId }, func, args }), IN_TAB_MS, "script");
  return res?.result;
}

async function inject(tabId) {
  await withLimit(chrome.scripting.executeScript({ target: { tabId }, files: ["content.js", "agent.js"] }), IN_TAB_MS, "inject");
}

async function waitForLoad(tabId, timeout = 15000) {
  const start = Date.now();
  while (Date.now() - start < timeout) {
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (!tab) throw new Error("The tab was closed");
    if (tab.status === "complete") return tab;
    await sleep(500);
  }
  return chrome.tabs.get(tabId);
}

// Every report carries the run's id: the app ignores reports of an older run (one still going in this browser after
// the app restarted) and tells such a run to stop when it checks in (pollControl).
let RUN_ID = null;
const report = (event, uid, detail = "", waiting = null) =>
  api("/api/autoapply/event", { method: "POST", body: JSON.stringify({ event, uid, detail, waiting, run: RUN_ID }) }).catch(() => null);
const cmdUrl = (uid, accept) => `/api/autoapply/command?run=${encodeURIComponent(RUN_ID || "")}${uid ? `&uid=${encodeURIComponent(uid)}` : ""}${accept ? `&accept=${accept}` : ""}`;  // accept: only take these commands, leave the rest for their own reader

// Pause until the user clicks Continue / Skip / Stop in the app.
let lastStep = "";
const status = (tabId, text, waiting = false) => {
  const uid = applyingTab[tabId];   // the same line goes to the app's Auto-apply page (live step feed)
  if (uid && text && lastStep !== uid + text) { lastStep = uid + text; report("step", uid, String(text).replace(/…$/, "")); }
  return inTab(tabId, (t, w) => window.__jfAgent && window.__jfAgent.showStatus(t, w), [text, waiting]).catch(() => null);
};

// Read the page; if it navigated or reloaded in between (helpers gone), re-inject and retry.
async function takeSnapshot(tabId) {
  for (let i = 0; i < 3; i++) {
    const snap = await inTab(tabId, () => (window.__jfAgent ? window.__jfAgent.snapshot() : null)).catch(() => null);
    if (snap) return snap;
    await sleep(1500);
    await ready(tabId).catch(() => null);
  }
  throw new Error("Couldn't read the page (it kept reloading): moved on");
}

// Inject helpers and wait until the page is really ready (loaded, nothing spinning, DOM + network quiet).
const scrolledPages = new Set(); // tabId|url already scrolled through once

async function ready(tabId) {
  await waitForLoad(tabId);
  await inject(tabId);
  let r = await inTab(tabId, () => window.__jfAgent.waitReady(3500, 400));  // LinkedIn & co. never go fully quiet
  // Indeed's apply pages really do load for a while ("Preparing your review", often 10-60 s): wait for them instead of reading
  // a half-built page. Any not-ready reason counts ("page kept changing" too), and on the review/form pages we also wait
  // until a Submit / Continue / Next button exists (it can draw after the page already looks quiet).
  {
    const t = await chrome.tabs.get(tabId).catch(() => null);
    if (/(^|\.)indeed\.com\//.test(t?.url || "")) {
      if (r && !r.ready) {
        await status(tabId, "Indeed is still preparing the page: waiting for it…");
        r = await inTab(tabId, () => window.__jfAgent.waitReady(20000, 700)).catch(() => r);
      }
      if (/smartapply\.indeed\.com/.test(t.url)) {
        const has = () => [...document.querySelectorAll("button,[role=button],a,input[type=submit]")].some((e) => /^(submit( your)?( application)?|review( your application)?|continue|next|apply|send|done)\b/i.test((e.innerText || e.value || "").trim()) && e.getBoundingClientRect().width > 2);
        let drawn = false;
        for (let i = 0; i < 14; i++) {
          const ok = await inTab(tabId, has).catch(() => true);
          if (ok) { drawn = true; break; }
          if (i === 0) await status(tabId, "Indeed is still drawing the page: waiting for the button…");
          await sleep(1500);
        }
        if (!drawn) await status(tabId, "Indeed never showed its Submit / Continue button in about 40 s: reading the page as it is (it may be a bot check or an error page)");
      }
    }
  }
  // First visit to a page: scroll through it once so lazy-loaded buttons exist.
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  const key = `${tabId}|${(tab?.url || "").split("#")[0]}`;
  if (tab && !scrolledPages.has(key)) {
    scrolledPages.add(key);
    await inTab(tabId, () => window.__jfAgent.scrollThrough()).catch(() => null);
    await inTab(tabId, () => window.__jfAgent.waitReady(2500, 400)).catch(() => null);
  }
  return r;
}

// Pause until the user acts. Resumes by itself when the problem is gone (challenge solved, signed in,
// required answers filled), or when the user clicks Continue / Skip / Stop in the app or in the tab's panel.
async function waitForUser(tabId, job, reason, kind) {
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (tab) {
    await chrome.tabs.update(tabId, { active: true });
    await chrome.windows.update(tab.windowId, { focused: true });
  }
  await report("waiting", job.uid, reason, { reason, url: tab?.url || "", title: job.title });
  let okStreak = 0;
  for (let i = 0; i < 900; i++) { // up to ~30 minutes
    await sleep(2000);
    const { command } = await api(cmdUrl(null, "continue,skip,stop,applied")).catch(() => ({ command: null }));
    if (command) {
      if (command === "continue") await report("resumed", job.uid);
      return command;
    }
    // Keep the panel visible (the page may have navigated) and check whether it's resolved.
    await inject(tabId).catch(() => null);
    await status(tabId, `Needs you: ${reason}`, true);
    const resolved = await inTab(tabId, (k) => {
      const a = window.__jfAgent;
      if (!a) return false;
      if (k === "answers") return a.emptyRequired().length === 0;
      // review: only when the form itself says it was sent (the user submitted it)
      if (k === "review") return /your response has been recorded|response (was |has been )?(recorded|submitted)|thanks for (submitting|filling)|form (was )?submitted/i.test(document.body?.innerText || "");
      return a.blockedState() === "";
    }, [kind]).catch(() => false);
    okStreak = resolved ? okStreak + 1 : 0;
    if (okStreak >= 2) { // stable for ~4 s
      await report("resumed", job.uid, "resolved, continuing");
      return "continue";
    }
  }
  return "skip";
}

// In "Auto-apply all", a job that needs you (sign in, CAPTCHA, a question, a form to submit) is SET ASIDE: its tab
// stays open, the run goes on with the next job, and comes back to it once you've done it (detected on the page)
// or pressed Continue for it in the app. A single job ("Auto-apply" on one job) still waits for you.
async function needsYou(tabId, job, reason, kind, mode) {
  if (mode !== "single") return { park: true, reason, kind };
  const cmd = await waitForUser(tabId, job, reason, kind);
  if (cmd === "stop") return { result: { event: "skipped", detail: "stopped by you", stop: true } };
  if (cmd === "skip") return { result: { event: "skipped", detail: `skipped by you (${reason})` } };
  return { continue: true };
}

// A job may not hold up "Auto-apply all": after JOB_MAX_MS it's set aside (tab left open, in "Waiting for you")
// and the run goes on. You can also end the current job any time from the Auto-apply page (Skip / I applied it /
// Stop): the poller below cancels it within ~2 s. A cancelled attempt stops at its next step and never touches its
// tab again (each attempt has its own token).
const JOB_MAX_MS = 8 * 60 * 1000;  // a long Easy Apply form (7-8 steps) fits; a stuck page doesn't hold the run
const cancelled = new WeakSet();
const ctl = { current: null, stop: false, paused: false };  // current = { uid, token, end(result) }

function jobTabs(uid) {
  return Object.entries(applyingTab).filter(([, u]) => u === uid).map(([id]) => +id);
}

async function applyWithLimit(job, settings, mode, resumeTabId = null) {
  if (mode === "single") return applyJob(job, settings, mode, resumeTabId);
  const token = {};
  let timer, end;
  const attempt = applyJob(job, settings, mode, resumeTabId, token);
  const limit = new Promise((res) => { timer = setTimeout(() => res({ timedOut: true }), JOB_MAX_MS); });
  const byYou = new Promise((res) => { end = res; });
  ctl.current = { uid: job.uid, token, end };
  let result;
  try {
    result = await Promise.race([attempt, limit, byYou]);
  } finally {
    clearTimeout(timer);
    ctl.current = null;
  }
  if (!result.timedOut && !result.byYou) return result;
  cancelled.add(token);
  attempt.catch(() => {});
  const tabs = jobTabs(job.uid);
  if (result.byYou) {  // Skip / I applied / Stop from the page: close its tabs, the page already recorded it
    for (const id of tabs) { delete applyingTab[id]; chrome.tabs.remove(id).catch(() => {}); }
    return result;
  }
  const tabId = tabs.pop();
  if (!tabId || !(await chrome.tabs.get(tabId).catch(() => null))) {
    return { event: "skipped", detail: `took over ${JOB_MAX_MS / 60000} min and its tab is gone` };
  }
  return { event: "parked", kind: "manual", tabId,
           reason: `Took over ${JOB_MAX_MS / 60000} min (stuck page?): finish it in the tab and press Continue, or Skip` };
}

// A post can ask for several things at once (Apply on the board + fill its Google Form + email the CV). The app sends
// the emails itself; here every form link is filled AND submitted first, then the job's own page is applied to.
async function applyWithForms(job, settings, mode) {
  const forms = job.forms || [];
  if (!forms.length) return applyWithLimit(job, settings, mode);
  const notes = [];
  let formOk = false;
  for (const url of forms) {
    if (ctl.stop) break;
    let r;
    try {
      r = await applyWithLimit({ ...job, url, forms: [], source: "Form", review: false }, settings, mode);
    } catch (err) {
      r = { event: "failed", detail: String(err.message || err).slice(0, 150) };
    }
    if (r.stop) return r;
    if (r.event === "applied") { formOk = true; notes.push("form submitted"); }
    else notes.push(`form ${r.event === "parked" ? "needs you (tab left open)" : r.event}: ${(r.detail || r.reason || "").slice(0, 100)}`);
    if (ctl.stop) break;
  }
  const main = ctl.stop ? { event: "skipped", detail: "stopped by you" } : await applyWithLimit(job, settings, mode);
  if (main.event === "parked" || main.stop) return main;
  const detail = [main.detail, ...notes].filter(Boolean).join("; ");
  return { ...main, event: formOk && main.event === "skipped" ? "applied" : main.event, detail };
}

// Chrome refuses tab changes for a moment sometimes ("Tabs cannot be edited right now"): try again a few times.
async function retryTabs(fn) {
  for (let i = 0; ; i++) {
    try { return await fn(); } catch (err) {
      if (i >= 5 || !/cannot be edited|dragging/i.test(String(err.message || err))) throw err;
      await sleep(1500);
    }
  }
}

// A normal Chrome window to open job tabs in. With every window closed (Chrome still running in the background),
// chrome.tabs.create failed with "No current window": 43 jobs in 3 days failed at once, and the failures paused LinkedIn.
// GOOGLE ACCOUNT (owner, Dec 4): Chrome has several Google accounts signed in and Google opens the FIRST one; Forms / Gmail / Docs pages the
// extension opens must use the owner's chosen account (setting google_account, sent with every run). Google honours ?authuser=<email>.
// Tabs we open (and tabs they open: forms.gle redirects, "Apply" links) are corrected on every navigation to a Google app page.
let GOOGLE_ACCOUNT = "";
chrome.storage.local.get("google_account").then((v) => { GOOGLE_ACCOUNT = (v && v.google_account) || GOOGLE_ACCOUNT; }).catch(() => {});
function setGoogleAccount(a) {
  a = String(a || "").trim();
  if (a === GOOGLE_ACCOUNT) return;
  GOOGLE_ACCOUNT = a;
  chrome.storage.local.set({ google_account: a }).catch(() => {});
}
const GOOGLE_APP = /^https:\/\/(docs|mail|drive|forms|calendar|meet|sites)\.google\.com\//i;
function withGoogleAccount(url) {
  if (!GOOGLE_ACCOUNT || !GOOGLE_APP.test(url || "")) return url;
  try {
    const u = new URL(url);
    if (u.searchParams.get("authuser") === GOOGLE_ACCOUNT || /\/u\/[^/]*@/.test(u.pathname)) return url;
    u.searchParams.set("authuser", GOOGLE_ACCOUNT);
    return u.toString();
  } catch (e) { return url; }
}
const ourTabs = new Set();
chrome.tabs.onCreated.addListener((tab) => { if (tab.openerTabId && ourTabs.has(tab.openerTabId)) ourTabs.add(tab.id); });
chrome.tabs.onRemoved.addListener((id) => ourTabs.delete(id));
chrome.tabs.onUpdated.addListener((id, info) => {
  if (!info.url || !ourTabs.has(id)) return;
  const want = withGoogleAccount(info.url);
  if (want !== info.url) chrome.tabs.update(id, { url: want }).catch(() => {});
});

async function openJobTab(url, active) {
  url = withGoogleAccount(url);
  const id = await openJobTabRaw(url, active);
  ourTabs.add(id);
  return id;
}

async function openJobTabRaw(url, active) {
  const wins = await chrome.windows.getAll({ windowTypes: ["normal"] }).catch(() => []);
  const win = wins.find((w) => w.focused) || wins.find((w) => w.state !== "minimized") || wins[0];
  if (!win) {
    const w = await chrome.windows.create({ url, focused: false, state: "normal" });
    return w.tabs[0].id;
  }
  return (await retryTabs(() => chrome.tabs.create({ windowId: win.id, url, active }))).id;
}

// ---- EYES: when the text agent is stuck, a screenshot with numbered boxes goes to a vision model (server), which
// answers with ONE action on a box. Budget per job: VISION_MAX actions.
const VISION_MAX = 6;
async function visionStep(tabId, job, why, history) {
  const tab = await chrome.tabs.get(tabId);
  await chrome.tabs.update(tabId, { active: true });
  const win = await chrome.windows.get(tab.windowId);
  if (win.state === "minimized") await chrome.windows.update(tab.windowId, { state: "normal" });
  await sleep(350);
  const marks = await inTab(tabId, (n) => window.__jfAgent.markBoxes(n), [70]);
  let image = "";
  try {
    await sleep(150);
    const url = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "jpeg", quality: 60 });
    image = url.split(",")[1] || "";
  } finally {
    await inTab(tabId, () => window.__jfAgent.clearBoxes(false)).catch(() => null);
  }
  const page = await inTab(tabId, () => ({ url: location.href, title: document.title, text: (document.body.innerText || "").replace(/\s+/g, " ").slice(0, 2500) })).catch(() => ({}));
  const d = await api("/api/autoapply/vision", { method: "POST", body: JSON.stringify({ job, why, history: history.slice(-8), marks, image, page }) });
  if (d.action === "click" || d.action === "type" || d.action === "tick") {
    const res = await inTab(tabId, (n, a, v) => window.__jfAgent.boxAct(n, a, v), [d.box, d.action === "type" ? "type" : "click", d.value || ""]).catch((e) => "error: " + e.message);
    await inTab(tabId, () => window.__jfAgent.waitReady(5000, 500)).catch(() => null);
    return { ...d, result: res };
  }
  return d;   // ask / none / done / skip: the caller decides
}

async function applyJob(job, settings, mode, resumeTabId = null, token = null) {
  let tabId = resumeTabId;
  if (!tabId) tabId = await openJobTab(job.source === "Form" ? job.url : fpTag(job.url, job.uid), mode === "single" || ["LinkedIn", "Indeed", "Internshala", "Wellfound", "Form"].includes(job.source));
  const opened = [tabId];
  let visions = 0;
  // One vision action; acted = it did something (look at the page again); done / ask = the model's verdict.
  const lookAndAct = async (why, history) => {
    if (visions >= VISION_MAX) return { acted: false };
    visions++;
    await status(tabId, `Looking at the page (vision ${visions}/${VISION_MAX})…`);
    const openOptions = () => inTab(tabId, () => [...document.querySelectorAll('[role=option], [role=menuitem], [role=listbox] li')]
      .filter((o) => o.getClientRects().length && getComputedStyle(o).visibility !== "hidden").length).catch(() => 0);
    let v, before = await openOptions();
    // Follow-up looks without handing back to the text agent while the last click OPENED a list (Nov 26 Google Form: vision opened the
    // "Passing Year" dropdown, the filler then ran again and closed it, 3 times): open -> pick is one move.
    for (let chain = 0; chain < 3; chain++) {
      v = await visionStep(tabId, job, chain ? `${why} | a list just opened after your click: pick the right option now` : why, history)
        .catch((e) => ({ action: "none", why: "vision error: " + String(e.message || e), error: true }));
      if (v.error) await report("step", job.uid, `Vision: ${v.why}`.slice(0, 190));   // never silent (Nov 26: a Naukri question was parked with no trace)
      history.push(`vision ${v.action} ${v.box || ""} (${String(v.why || v.question || "").slice(0, 50)})${v.result ? " -> " + v.result : ""}`);
      if (v.action !== "click" || !/clicked/.test(String(v.result || "")) || visions >= VISION_MAX + 2) break;
      const after = await openOptions();
      if (after <= before) break;
      visions++;
      before = after;
    }
    if (v.action === "done") return { acted: false, done: true, v };
    if (v.action === "ask") return { acted: false, ask: v.question || v.why || why };
    return { acted: ["click", "type", "tick"].includes(v.action) && /clicked|typed/.test(String(v.result || "")), v };
  };
  applyingTab[tabId] = job.uid;
  let parked = false;
  const park = (reason, kind, extra) => {
    parked = true;
    return { event: "parked", reason, kind, tabId, ...(extra || {}) };
  };
  try {
    let filled = false;
    let submitted = false;
    let disappearedAfterSubmit = 0;
    let refills = 0;
    let rescanned = false;
    let reloads = 0;
    let forced = 0;
    let resumeTried = false;
    let lastChatQ = null;
    let naukriNoQ = 0;
    let naukriSaved = false;   // Save was pressed for the question on screen (lastChatQ)
    let coverTried = false;
    const history = [];
    for (let step = 0; step < (settings.max_steps || 28); step++) {
      if (token && cancelled.has(token)) { parked = true; return { event: "skipped", detail: "timed out" }; }  // set aside meanwhile
      let r;
      try {
        r = await ready(tabId);
      } catch (err) {
        if (!(await chrome.tabs.get(tabId).catch(() => null))) throw new Error("The tab was closed");
        if (/frame|removed|navigat|context|cannot access|no tab|error page/i.test(String(err.message || err))) {
          // The page reloaded while we looked at it: look again, but only a few times (Internshala pages kept
          // reloading in the background tab and each job hit the 6-min limit).
          if (++reloads >= 3) return { event: "failed", detail: "the page keeps reloading (3 times): moved on" };
          await sleep(2000);
          continue;
        }
        throw err;
      }
      await status(tabId, r && !r.ready ? `Page still busy (${r.reason}); continuing anyway…` : "Reading the page…");
      let snapshot = await takeSnapshot(tabId);

      // Security checks: automatic ones get time to finish; real challenges go to the user.
      if (snapshot.blocked === "challenge" || snapshot.blocked === "challenge-loading") {
        await status(tabId, "Waiting for the site's security check…");
        for (let i = 0; i < 8 && snapshot.blocked; i++) {
          await sleep(2000);
          snapshot = await takeSnapshot(tabId);
        }
      }
      if (snapshot.blocked) {
        const reason = snapshot.blocked === "login" ? "Sign in on this site" : "Solve the security check (CAPTCHA)";
        const n = await needsYou(tabId, job, reason, "blocked", mode);
        if (n.park) return park(reason, "blocked");
        if (n.result) return n.result;
        filled = false;
        continue;
      }

      // LinkedIn's resume step: upload this job's tailored resume once (it becomes the selected one)
      if (job.source === "LinkedIn" && !resumeTried && /select or upload a resume/i.test(snapshot.text || "")) {
        resumeTried = true;
        await status(tabId, "Uploading the tailored resume…");
        const r = await linkedinUploadResume(tabId, job.uid);
        history.push(`resume (${r})`);
        await report("step", job.uid, `Resume: ${r}`);
        if (/uploaded/.test(r)) snapshot = await takeSnapshot(tabId);
      }
      if (job.source === "LinkedIn" && !coverTried && /cover letter\s*\*/i.test(snapshot.text || "")) {   // required cover letter
        coverTried = true;
        await status(tabId, "Uploading a cover letter…");
        const r = await linkedinUploadResume(tabId, job.uid, "cover");
        history.push(`cover (${r})`);
        await report("step", job.uid, `Cover letter: ${r}`);
        if (/uploaded/.test(r)) snapshot = await takeSnapshot(tabId);
      }
      const decision = await api("/api/autoapply/decide", {
        method: "POST",
        body: JSON.stringify({ job, snapshot, filled, submitted, history, caps: ["vision", "goto"] }),
      });
      history.push(`${decision.action} ${decision.key || ""} (${(decision.reason || "").slice(0, 60)})`);

      if (decision.action === "done") {   // the app's verifier saw the board's own proof (evidence) before saying done
        await status(tabId, "Applied ✓");
        return { event: "applied", detail: `${job.source}${decision.evidence ? " | proof: " + decision.evidence.signal : ""}` };
      }
      if (decision.action === "skip") {
        // The site says you've applied before: that counts as applied, not skipped.
        if (/^already applied to this job earlier/i.test(decision.reason || "")) {  // only the server's page-text rule (an AI guess is not proof)
          return { event: "applied", detail: "already applied earlier" };
        }
        // "No apply button" is often content that appears only after scrolling: look once more (never for a typed outcome: refused / unconfirmed...)
        if (!rescanned && !decision.code && /button|apply|not (visible|present|found|shown)|no .*(link|option)/i.test(decision.reason || "")) {
          rescanned = true;
          await status(tabId, "Looking further down the page…");
          await inTab(tabId, () => window.__jfAgent.scrollThrough()).catch(() => null);
          await inTab(tabId, () => window.__jfAgent.waitReady(4000, 400)).catch(() => null);
          continue;
        }
        return { event: "skipped", detail: decision.reason };
      }
      if (decision.action === "needs_user") {
        const n = await needsYou(tabId, job, decision.reason, "manual", mode);
        if (n.park) return park(decision.reason, "manual");
        if (n.result) return n.result;
        filled = false;
        continue;
      }
      if (decision.action === "vision") {   // the text agent is stuck: look at the page and act on what is SEEN
        const v = await lookAndAct(decision.reason || "stuck", history);
        if (v.acted && v.v?.is_submit) submitted = true;
        if (v.acted || v.done) { filled = false; continue; }
        if (v.ask) {
          const reason = `Answer: ${String(v.ask).slice(0, 150)}`;
          const n = await needsYou(tabId, job, reason, "answers", mode);
          if (n.park) return park(reason, "answers");
          if (n.result) return n.result;
          continue;
        }
        return { event: "skipped", detail: `${decision.reason || "stuck"} (vision found no safe next step)` };
      }
      if (decision.action === "goto" && decision.url) {   // back to the job page to read the board's own proof (Internshala)
        await status(tabId, "Checking the job page for the board's confirmation…");
        await chrome.tabs.update(tabId, { url: decision.url });
        await sleep(2500);
        continue;
      }
      if (decision.action === "wait") {  // Naukri shows the next recruiter question a moment after Save
        await status(tabId, "Waiting for the next question…");
        await sleep(2000);
        continue;
      }
      if (decision.action === "fill") {
        if (filled) {
          if (refills++ >= 1) {
            const v = await lookAndAct("the form looks filled to the filler but the page does not move on", history);
            if (v.acted && v.v?.is_submit) submitted = true;
            if (v.acted || v.done) { filled = false; continue; }
            return { event: "skipped", detail: "AI kept asking to fill an already-filled form" };
          }
          filled = false;
        }
        if (job.source === "Naukri") {   // Naukri's chat draws the NEXT question 1-3 s after Save: never fill against the greeting or the
          // question just answered (Nov 26: the filler read the greeting, guessed the 1st answer and gave up on the 2nd)
          const readQ = () => inTab(tabId, () => {
            const box = document.querySelector('[class*="chatbot" i]');
            if (!box) return null;
            const GREET = /thank you for showing interest|kindly answer all/i;
            const m = [...box.querySelectorAll('[class*="botMsg" i]')].filter((x) => x.getClientRects().length);
            const last = m.length ? m[m.length - 1].innerText.trim() : "";
            if (last && !GREET.test(last)) return last;
            // Dec 4: the newest question was not a botMsg bubble (drawn with the answer box): the last line of the chat ending in "?"
            const lines = (box.innerText || "").split(/[\r\n]+/).map((l) => l.trim()).filter((l) => l.length > 8 && !GREET.test(l));
            const ql = [...lines].reverse().find((l) => /\?\s*$/.test(l));
            return ql || last;
          }).catch(() => null);
          // A question is "already answered" only after Save was pressed for it (Dec 4: the question was marked answered when the filler RAN;
          // a fill that found no answer, or an option clicked by the eyes without Save, left it on screen = "no new question" = set aside).
          const isOld = (x) => naukriSaved && (x === lastChatQ || (lastChatQ && x.startsWith(lastChatQ)));
          const GREETQ = /thank you for showing interest|kindly answer all/i;
          let q = await readQ();
          for (let i = 0; q !== null && i < 16 && (!q || isOld(q) || GREETQ.test(q)); i++) {
            await sleep(500);
            q = await readQ();
          }
          const stale = q !== null && (!q || isOld(q) || GREETQ.test(q));
          if (stale) {   // no new question: never answer again (a duplicate answer can land on the wrong question); look at the page instead
            if (++naukriNoQ >= 3) {
              const n = await needsYou(tabId, job, "Answer: Naukri shows no new question (check the chat)", "answers", mode);
              // kind "chat" (Nov 27): "answers" counted as resolved at once (a chat has no empty required field), so the job was
              // resumed every 30 s and sent the same answer ~20 times. Resume only when the chat shows a DIFFERENT question.
              if (n.park) return park("Answer: Naukri shows no new question (check the chat)", "chat", { chatQ: q || lastChatQ || "" });
              if (n.result) return n.result;
            }
            history.push("wait  (no new Naukri question yet)");
            continue;
          }
          naukriNoQ = 0;
          if (q !== lastChatQ) naukriSaved = false;   // a new question: not sent yet
          lastChatQ = q;
        }
        await status(tabId, "Filling the form…");
        await inTab(tabId, () => window.__jobFinderFill(false));
        filled = true;   // "the filler ran on this step"; what is still EMPTY is read from the page below (and by the app from every snapshot)
        await inTab(tabId, () => window.__jfAgent.waitReady(4000, 400));
        await sleep(300);
        let missing = await inTab(tabId, () => window.__jfAgent.emptyRequired());
        for (let tries = 0; missing?.length && tries < 3; tries++) {   // eyes first: custom widgets the filler can't operate
          const v = await lookAndAct(`required fields still empty after the filler: ${missing.slice(0, 4).join("; ")}`, history);
          if (!v.acted) break;
          missing = await inTab(tabId, () => window.__jfAgent.emptyRequired());
        }
        if (missing?.length) {
          const reason = `Answer: ${missing.slice(0, 3).join(", ")}`;
          const n = await needsYou(tabId, job, reason, "answers", mode);
          if (n.park) return park(reason, "answers");
          if (n.result) return n.result;
        }
        continue;
      }
      // click
      const target = (snapshot.items || []).find((it) => it.key === decision.key);
      if (job.source === "Naukri" && target && /^\s*(save|send|submit|next)\b/i.test(target.text || target.label || "")) naukriSaved = true;
      // A form from the job post's own instructions (Google Form...): filled, but YOU check it and submit.
      if (job.review && decision.is_submit) {
        const reason = "Form filled: check the answers and press Submit yourself";
        if (mode !== "single") return park(reason, "review");
        const cmd = await waitForUser(tabId, job, reason, "review");
        if (cmd === "stop") return { event: "skipped", detail: "stopped by you", stop: true };
        if (cmd === "skip") return { event: "skipped", detail: "form not submitted (skipped by you)" };
        return { event: "applied", detail: "form filled; submitted by you" };
      }
      // The same forward button pressed twice and the page didn't move on = the page refused a value: read its error messages and answer
      // those fields again WITH the error (never a blind guess). Nothing to repair -> the app ends the job as "no progress" / needs you.
      const prevClicks = history.filter((h) => h.startsWith("click"));
      if (prevClicks.length >= 2 && prevClicks[prevClicks.length - 1] === prevClicks[prevClicks.length - 2] && forced < 3) {
        forced++;
        await status(tabId, "Fixing the answers the page refused…");
        const n = await inTab(tabId, () => (window.__jfRepair ? window.__jfRepair() : 0)).catch(() => 0);
        if (n) await sleep(500);
      }
      await status(tabId, `Pressing “${(target?.text || target?.label || decision.key).slice(0, 40)}”…`);
      await sleep(rand(decision.is_submit ? settings.before_submit : settings.step_delay));
      const before = new Set((await chrome.tabs.query({})).map((t) => t.id));
      const ok = await inTab(tabId, (k) => window.__jfAgent.click(k), [decision.key]);
      if (!ok) {
        // After our own Submit the form is gone and so are its buttons (Internshala, Nov 18: applied, but logged as
        // skipped): look at the page again; the app confirms "Applied" / the confirmation text and ends the job as done.
        if (submitted && ++disappearedAfterSubmit <= 3) {
          await sleep(900);
          continue;
        }
        const v = await lookAndAct(`the button '${(target?.text || target?.label || decision.key).slice(0, 40)}' the agent chose is gone from the page`, history);
        if (v.acted && v.v?.is_submit) submitted = true;
        if (v.acted || v.done) { filled = false; continue; }
        return { event: "skipped", detail: "the chosen button disappeared" };
      }
      if (decision.is_submit) submitted = true;
      await sleep(600);
      // Followed a link that opened a new tab (e.g. "Apply on company site")? Continue there. Naukri opens the company tab only after its
      // apply call answers (1-3 s) and without an opener (Nov 27: 6 jobs were judged on Naukri's showAcp page and skipped): a company-site
      // click waits up to 8 s and also takes a new tab in the same window.
      const curWin = (await chrome.tabs.get(tabId).catch(() => null))?.windowId;
      const siteClick = /company site button/i.test(decision.reason || "");
      let newTab = null;
      for (let w = 0; w < (siteClick ? 16 : 1); w++) {
        const all = (await chrome.tabs.query({})).filter((t) => !before.has(t.id));
        newTab = all.find((t) => t.openerTabId === tabId) || (siteClick ? all.find((t) => t.windowId === curWin) : null);
        if (newTab) break;
        await sleep(500);
      }
      if (newTab) {
        tabId = newTab.id;
        opened.push(tabId);
        applyingTab[tabId] = job.uid;
      }
      filled = false;
    }
    return { event: "skipped", detail: "too many steps" };
  } finally {
    if (!parked && !(token && cancelled.has(token))) {  // a timed-out attempt leaves its tab to the set-aside job
      for (const id of opened) delete applyingTab[id];
      if (mode !== "single") for (const id of opened) chrome.tabs.remove(id).catch(() => {});
    }
  }
}

// A set-aside job holds the whole run (and live apply cannot start new jobs) while it waits: 10 min, then the run moves on and the TAB STAYS
// OPEN for you (Nov 26: 3 Indeed CAPTCHAs froze applying for 45 min).
const PARK_MAX_MS = 10 * 60 * 1000;
// The board's own "it went through" (Indeed post-apply URL / confirmation texts): seen on a set-aside tab = you finished it.
const DONE_URL = /smartapply\.indeed\.com\/.*post-apply|indeed\.com\/.*applystatus|\/application-submitted|naukri\.com\/.*apply-confirmation/i;
const DONE_TEXT = "your application has been (submitted|sent)|application (was )?(submitted|sent) successfully|you('ve| have) applied|" +
                  "applied successfully|successfully applied|thank you for applying|thanks for applying|we('ve| have) received your application";

// Has the user done what a set-aside job needed? (sign-in / CAPTCHA gone, answers filled, form submitted).
// "manual" (e.g. an OTP or a question the AI can't answer) only resumes when you press Continue.
async function parkedResolved(tabId, kind, chatQ) {
  if (kind === "manual") return false;
  if (kind === "chat") return inTab(tabId, (old) => {   // resolved = the chat moved on (you answered) or closed
    const box = document.querySelector('[class*="chatbot" i]');
    if (!box) return true;
    const m = [...box.querySelectorAll('[class*="botMsg" i]')].filter((x) => x.getClientRects().length);
    const q = m.length ? m[m.length - 1].innerText.trim() : "";
    return !!q && q !== old && !q.startsWith(old);
  }, [chatQ || ""]).catch(() => false);
  return inTab(tabId, (k) => {
    const a = window.__jfAgent;
    if (!a) return false;
    if (k === "answers") return a.emptyRequired().length === 0;
    if (k === "review") return /your response has been recorded|response (was |has been )?(recorded|submitted)|thanks for (submitting|filling)|form (was )?submitted/i.test(document.body?.innerText || "");
    return a.blockedState() === "";
  }, [kind]).catch(() => false);
}

// Reads your clicks on the Auto-apply page every 2 s while a run is going (also while a job is being applied):
// run commands (stop / pause / resume / skip = skip the current job / applied = you applied the current job) and
// per set-aside job (open / continue / skip / applied).
async function pollControl(parked) {
  const { command } = await api(cmdUrl(null, "stop,pause,resume,skip,applied")).catch(() => ({ command: null }));
  if (command === "stop") {
    ctl.stop = true;
    ctl.current?.end({ byYou: true, event: "skipped", detail: "run stopped by you" });
  } else if (command === "pause") ctl.paused = true;
  else if (command === "resume") ctl.paused = false;
  else if (command === "skip" && ctl.current) ctl.current.end({ byYou: true, event: "skipped", detail: "skipped by you", reported: true });
  else if (command === "applied" && ctl.current) ctl.current.end({ byYou: true, event: "applied", detail: "applied by you", reported: true });
  for (const [uid, p] of [...parked]) {
    const r = await api(cmdUrl(uid)).catch(() => ({ command: null }));
    if (!r.command) continue;
    if (r.command === "open") {
      const tab = await chrome.tabs.get(p.tabId).catch(() => null);
      if (tab) { await chrome.tabs.update(p.tabId, { active: true }); await chrome.windows.update(tab.windowId, { focused: true }); }
    } else if (r.command === "applied" || r.command === "skip") {  // the page already recorded it: just tidy up
      parked.delete(uid);
      delete applyingTab[p.tabId];
      if (r.command === "skip") chrome.tabs.remove(p.tabId).catch(() => {});
    } else if (r.command === "continue") p.resume = true;
  }
}

// One pass over the set-aside jobs: resume those that are ready, skip those whose tab is gone / that waited too long.
async function serviceParked(parked, settings, mode) {
  for (const [uid, p] of [...parked]) {
    if (ctl.stop) return;
    const tab = await chrome.tabs.get(p.tabId).catch(() => null);
    if (tab && !p.sawDone) {   // remember the board's own confirmation while the tab is open: you may finish and close it between two passes
      // Same proof rule as verify.py: Indeed = its post-apply URL only, and page TEXT never counts while the tab is still on a form step
      // (Nov 27: two Indeed review pages left unsubmitted were marked "applied by you" when the window was closed; Indeed sent no mail).
      const u = tab.url || "";
      const formStep = /smartapply\.indeed\.com\/.*\/form\/|indeed\.com\/.*indeedapply\/form|\/review-module|\/questions-module/i.test(u);
      p.sawDone = DONE_URL.test(u) || (!formStep && !/indeed\.com/i.test(u) &&
        !!(await inTab(p.tabId, (re) => new RegExp(re, "i").test((document.body?.innerText || "").slice(0, 6000)), [DONE_TEXT]).catch(() => false)));
    }
    let outcome = null;
    if (!tab && p.sawDone) outcome = { event: "applied", detail: "applied by you (the board confirmed it before the tab closed)" };
    else if (!tab) outcome = { event: "skipped", detail: "tab closed (if you applied there, press “I applied” next time)" };
    else if (Date.now() - p.since > PARK_MAX_MS) outcome = { event: "skipped", detail: `waited ${PARK_MAX_MS / 60000} min for you (${p.reason}); the tab is left open: finish it there and press "I applied"` };
    else if (p.kind === "review" && (p.resume || (await parkedResolved(p.tabId, p.kind)))) {
      outcome = { event: "applied", detail: "form filled; submitted by you" };
    } else if (p.resume || (await parkedResolved(p.tabId, p.kind, p.chatQ))) {
      parked.delete(uid);
      await report("resumed", uid, "continuing this application");
      let result;
      try {
        result = await applyWithLimit(p.job, settings, mode, p.tabId);
      } catch (err) {
        result = { event: "failed", detail: String(err.message || err).slice(0, 200) };
      }
      await finish(parked, p.job, result);
      continue;
    }
    if (outcome) {
      parked.delete(uid);
      delete applyingTab[p.tabId];
      if (tab && outcome.event !== "applied" && !/^waited /.test(outcome.detail || "")) chrome.tabs.remove(p.tabId).catch(() => {});   // timed out: left open for you
      await report(outcome.event, uid, outcome.detail);
    }
  }
}

async function finish(parked, job, result) {
  if (result.event === "parked") {
    const prev = parked.get(job.uid);   // a job parked again keeps its first time: PARK_MAX_MS counts from the first wait
    parked.set(job.uid, { job, tabId: result.tabId, kind: result.kind, reason: result.reason, chatQ: result.chatQ, since: prev?.since || job.__parkedSince || Date.now() });
    job.__parkedSince = job.__parkedSince || Date.now();
    await report("parked", job.uid, result.reason, { reason: result.reason, url: "", title: job.title });
  } else if (!result.reported) {  // Skip / I applied from the page were recorded by the app already
    await report(result.event, job.uid, result.detail);
  }
}

// The extension PULLS a run the app has started (consumer model): the page no longer has to be open. The app keeps
// the started run as "pending"; this asks for it every ~30 s (an alarm wakes the worker) and starts it once.
const PENDING_ALARM = "jf-autoapply-pending";
let pulling = false;
async function pullPendingRun() {
  if (running || pulling) return;
  pulling = true;
  let r = null, t0 = Date.now();
  try {
    // long poll: the app holds this request up to 25 s and answers the moment a run is started, so a run begins at once
    // (the alarm below only has to re-open the poll); an older app ignores ?wait and answers straight away
    r = await api("/api/autoapply/pending?wait=25").catch(() => null);
    if (r && r.start && !running) await runQueue(r.start);
  } finally { pulling = false; }
  if (!running) setTimeout(() => pullPendingRun().catch(() => {}), r && (r.start || Date.now() - t0 > 3000) ? 300 : 5000);   // keep one long poll open: the next job is taken the moment it is queued (5 s pause when the app does not answer)
}
function ensurePendingAlarm() { chrome.alarms.create(PENDING_ALARM, { periodInMinutes: 0.5 }); }
chrome.alarms.onAlarm.addListener((a) => { if (a.name === PENDING_ALARM) pullPendingRun().catch(() => {}); });
chrome.runtime.onInstalled.addListener(ensurePendingAlarm);
chrome.runtime.onStartup.addListener(ensurePendingAlarm);
ensurePendingAlarm();

async function runQueue(start) {
  if (running) {
    // A new Start replaces the run still going here (e.g. from before the app restarted): end it, then start.
    ctl.stop = true;
    ctl.current?.end({ byYou: true, event: "skipped", detail: "replaced by a new run", reported: true });
    for (let i = 0; i < 100 && running; i++) await sleep(200);
    if (running) return { ok: false, error: "The previous auto-apply run didn't stop. Reload the extension and try again." };
  }
  running = true;
  RUN_ID = start.run_id || null;
  ctl.stop = false;
  ctl.paused = false;
  // Chrome stops idle extension workers after ~30 s; a cheap API call every 20 s keeps this run alive.
  const keepAlive = setInterval(() => chrome.runtime.getPlatformInfo(() => {}), 20000);
  const { queue, settings, mode } = start;
  if (settings && settings.google_account !== undefined) setGoogleAccount(settings.google_account);
  const parked = new Map();  // uid -> { job, tabId, kind, reason, since, resume }
  let polling = false;
  const poller = mode === "single" ? null : setInterval(async () => {
    if (polling) return;
    polling = true;
    try { await pollControl(parked); } catch (_) { /* app restarting: next time */ } finally { polling = false; }
  }, 2000);
  (async () => {
    try {
      for (let i = 0; i < queue.length && !ctl.stop; i++) {
        while (ctl.paused && !ctl.stop) {  // paused from the page: set-aside jobs are still looked after
          await sleep(2000);
          if (parked.size) await serviceParked(parked, settings, mode);
        }
        if (ctl.stop) break;
        const job = queue[i];
        await report("job_start", job.uid);
        let result;
        try {
          result = await applyWithForms(job, settings, mode);
        } catch (err) {
          result = { event: "failed", detail: String(err.message || err).slice(0, 200) };
        }
        await finish(parked, job, result);
        if (result.stop) ctl.stop = true;
        if (mode === "single") {
          const { command } = await api(cmdUrl(null, "stop")).catch(() => ({ command: null }));
          if (command === "stop") ctl.stop = true;
        }
        if (parked.size && !ctl.stop) await serviceParked(parked, settings, mode);  // anything you finished meanwhile
        if (!ctl.stop && i < queue.length - 1) {  // a human-like pause, cut short by Stop
          const until = Date.now() + rand(settings.between_jobs);
          while (!ctl.stop && Date.now() < until) await sleep(500);
        }
      }
      // Queue done: now only the set-aside jobs are left. Keep checking them until each is done or skipped.
      let lastCheck = Date.now();
      while (parked.size && !ctl.stop) {
        await sleep(3000);
        await serviceParked(parked, settings, mode);
        // The app ends a run nobody answers for 10 min; this worker used to keep waiting for set-aside jobs (up to 45 min)
        // and, being "running", never took the next job (Nov 24: 25 min of silence). Leave when the app's run is over.
        if (Date.now() - lastCheck > 15000) {
          lastCheck = Date.now();
          const st = await api("/api/autoapply").catch(() => null);
          if (st && (!st.running || (st.run_id && RUN_ID && st.run_id !== RUN_ID))) ctl.stop = true;
        }
      }
    } finally {
      if (poller) clearInterval(poller);
      for (const [uid, p] of parked) {  // stopped with jobs still set aside: their tabs stay open for you
        delete applyingTab[p.tabId];
        await report("skipped", uid, `run stopped while it waited for you (${p.reason}); the tab is still open`);
      }
      clearInterval(keepAlive);
      running = false;
      await report("finished", null);
      setTimeout(() => pullPendingRun().catch(() => {}), 300);   // the next queued job: no waiting for the 30 s alarm
    }
  })();
  return { ok: true };
}

// ---------------------------------------------------------------- WhatsApp outreach (WhatsApp Web)
// Opens each chat with the message pre-typed (web.whatsapp.com/send?phone=…&text=…) in YOUR logged-in
// WhatsApp Web and presses Send. One tab is reused; there is a pause between messages.

let waRunning = false;

function waPageState() {
  const text = document.body ? document.body.innerText : "";
  if (/phone number shared via url is invalid|isn.t on whatsapp/i.test(text)) return { state: "invalid" };
  const useHere = [...document.querySelectorAll("button, [role=button]")].find((b) => /^use here$/i.test(b.innerText.trim()));
  if (useHere) { useHere.click(); return { state: "loading" }; }
  if (document.querySelector('canvas[aria-label*="scan" i], [data-ref] canvas') || /scan (the|this) qr|log ?in with phone number|steps to log in/i.test(text))
    return { state: "login" };
  const icon = document.querySelector('[data-icon="send"], [data-icon="wds-ic-send-filled"], [data-icon*="send" i]');
  const btn = (icon && icon.closest('button, [role="button"]')) || document.querySelector('footer button[aria-label="Send"], button[aria-label="Send"]');
  if (btn) return { state: "ready" };
  return { state: "loading" };
}

function waPressSend() {
  const icon = document.querySelector('[data-icon="send"], [data-icon="wds-ic-send-filled"], [data-icon*="send" i]');
  const btn = (icon && icon.closest('button, [role="button"]')) || document.querySelector('footer button[aria-label="Send"], button[aria-label="Send"]');
  if (!btn) return false;
  btn.click();
  return true;
}

function waComposerEmpty() {
  const box = document.querySelector('footer [contenteditable="true"]');
  return !box || !box.innerText.trim();
}

async function waSendOne(tabId, item) {
  const url = `https://web.whatsapp.com/send?phone=${item.phone}&text=${encodeURIComponent(item.text)}&type=phone_number&app_absent=0`;
  await chrome.tabs.update(tabId, { url });
  await sleep(3000);
  const start = Date.now();
  let askedLogin = false;
  while (Date.now() - start < (askedLogin ? 240000 : 75000)) {
    if (!(await chrome.tabs.get(tabId).catch(() => null))) return { ok: false, error: "The WhatsApp tab was closed" };
    await waitForLoad(tabId, 30000).catch(() => null);
    const st = (await inTab(tabId, waPageState).catch(() => null)) || { state: "loading" };
    if (st.state === "invalid") return { ok: false, error: "number is not on WhatsApp" };
    if (st.state === "login" && !askedLogin) {
      askedLogin = true;
      await chrome.tabs.update(tabId, { active: true });
      await inTab(tabId, () => alert("FresherPilot: scan the QR code to log in to WhatsApp Web. Sending continues by itself after you log in.")).catch(() => {});
    }
    if (st.state === "ready") {
      await sleep(800 + Math.random() * 1200);
      if (!(await inTab(tabId, waPressSend).catch(() => false))) continue;
      for (let i = 0; i < 10; i++) {
        await sleep(700);
        if (await inTab(tabId, waComposerEmpty).catch(() => false)) return { ok: true };
      }
      return { ok: false, error: "pressed Send but the message didn't go out" };
    }
    await sleep(1500);
  }
  return { ok: false, error: askedLogin ? "WhatsApp Web login wasn't completed" : "WhatsApp Web didn't load the chat" };
}

async function runWhatsApp({ items, gap }) {
  if (waRunning) return { ok: false, error: "WhatsApp messages are already being sent" };
  if (!items?.length) return { ok: true, count: 0 };
  waRunning = true;
  const keepAlive = setInterval(() => chrome.runtime.getPlatformInfo(() => {}), 20000);
  (async () => {
    let tabId;
    try {
      const [existing] = await chrome.tabs.query({ url: "https://web.whatsapp.com/*" });
      tabId = existing ? existing.id : (await chrome.tabs.create({ url: "https://web.whatsapp.com/", active: false })).id;
      for (let i = 0; i < items.length; i++) {
        const item = items[i];
        let r;
        try {
          r = await waSendOne(tabId, item);
        } catch (err) {
          r = { ok: false, error: String(err.message || err).slice(0, 200) };
        }
        await api("/api/outreach/event", {
          method: "POST",
          body: JSON.stringify({ uid: item.uid, channel: "whatsapp", to: item.phone, ok: r.ok, error: r.error || "" }),
        }).catch(() => {});
        if (/tab was closed/i.test(r.error || "")) break;
        if (i < items.length - 1) await sleep(rand(gap || [25, 45]));
      }
    } finally {
      clearInterval(keepAlive);
      waRunning = false;
    }
  })();
  return { ok: true, count: items.length };
}

// ---------------------------------------------------------------- Naukri sweep
// Naukri has no free API, so the app's Naukri coverage comes from here when Apify credit runs out:
// open the user's Naukri searches in one background tab of this browser (a normal page visit, at a
// human pace), read the job cards on each results page and send them to the app.

let naukriRunning = false;

// Runs inside the Naukri results page.
function readNaukriCards() {
  const out = [];
  const seen = new Set();
  const pick = (el, sels) => {
    for (const s of sels) {
      const x = el.querySelector(s);
      if (x && x.textContent.trim()) return x.textContent.trim();
    }
    return "";
  };
  let cards = [...document.querySelectorAll(".srp-jobtuple-wrapper, article.jobTuple, .cust-job-tuple")];
  if (!cards.length) cards = [...document.querySelectorAll('a[href*="/job-listings-"]')].map((a) => a.closest("article, li, div") || a);
  for (const c of cards) {
    const a = c.matches && c.matches('a[href*="/job-listings-"]') ? c : c.querySelector('a.title, a[href*="/job-listings-"]');
    if (!a) continue;
    const url = a.href.split("?")[0];
    if (seen.has(url)) continue;
    seen.add(url);
    out.push({
      id: c.getAttribute && (c.getAttribute("data-job-id") || ""),
      title: (a.getAttribute("title") || a.textContent || "").trim(),
      url,
      company: pick(c, ["a.comp-name", ".comp-name", ".companyInfo a", "[class*='comp-name']"]),
      experience: pick(c, [".expwdth", ".exp-wrap", ".experience", "[class*='exp-wrap']"]),
      location: pick(c, [".locWdth", ".loc-wrap", ".location", "[class*='loc-wrap']"]),
      salary: pick(c, [".sal-wrap", ".salary", "[class*='sal-wrap']"]),
      posted: pick(c, [".job-post-day", "[class*='post-day']"]),
      description: pick(c, [".job-desc", ".job-description", "[class*='job-desc']"]),
      skills: [...c.querySelectorAll(".tags-gt li, ul.tags li")].map((li) => li.textContent.trim()).filter(Boolean),
    });
  }
  const head = `${document.title} ${(document.body?.innerText || "").slice(0, 600)}`;
  return {
    jobs: out,
    blocked: /captcha|access denied|are you a robot|unusual traffic/i.test(head),
    empty: /no (matching )?jobs? found|didn.t find any jobs/i.test((document.body?.innerText || "").slice(0, 4000)),
  };
}

async function readNaukriPage(tabId, url) {
  await chrome.tabs.update(tabId, { url });
  await waitForLoad(tabId, 30000).catch(() => null);
  for (let i = 0; i < 20; i++) { // the results render after the page loads
    await sleep(1000);
    const r = await inTab(tabId, readNaukriCards).catch(() => null);
    if (r && (r.jobs.length || r.blocked || r.empty)) return r;
  }
  return { jobs: [], blocked: false, empty: true };
}

async function runNaukriSweep() {
  if (naukriRunning) return { ok: true, already: true };
  const plan = await api("/api/naukri/sweep");
  naukriRunning = true;
  (async () => {
    let tabId = null;
    const total = { pages: 0, read: 0, added: 0 };
    try {
      tabId = (await chrome.tabs.create({ url: "about:blank", active: false })).id;
      for (const base of plan.urls) {
        let lastIds = "";
        for (let page = 1; page <= (plan.max_pages || 5); page++) {
          const url = page === 1 ? base : base.replace(/-jobs\?/, `-jobs-${page}?`);
          const r = await readNaukriPage(tabId, url);
          total.pages++;
          if (r.blocked) throw new Error("Naukri showed a check page; open naukri.com once in this browser, then fetch again");
          const ids = r.jobs.map((j) => j.url).join("|");
          if (!r.jobs.length || ids === lastIds) break; // past the last page
          lastIds = ids;
          total.read += r.jobs.length;
          const res = await api("/api/import_jobs", { method: "POST", body: JSON.stringify({ kind: "naukri", jobs: r.jobs }) }).catch(() => null);
          total.added += res?.added || 0;
          if (r.jobs.length < 15) break; // last page
          await sleep(rand(plan.gap_seconds || [4, 8]));
        }
        await sleep(rand(plan.gap_seconds || [4, 8]));
      }
      await chrome.storage.local.set({ naukriSweep: { at: Date.now(), ...total, error: null } });
    } catch (e) {
      await chrome.storage.local.set({ naukriSweep: { at: Date.now(), ...total, error: String(e.message || e) } });
    } finally {
      if (tabId) chrome.tabs.remove(tabId).catch(() => {});
      naukriRunning = false;
    }
  })();
  return { ok: true, started: true, searches: plan.urls.length };
}

// Naukri is read by Apify only (Nov 5 2026: one pipeline per board): no automatic sweep in this browser. An alarm
// left by an older version is removed. The manual "jf-naukri-sweep" message still works if ever needed.
chrome.alarms.clear("naukri-sweep");

// ---------------------------------------------------------------- messages

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  (async () => {
    switch (msg.type) {
      case "jf-autofill": {
        // Which job is this tab for? Its own mapping, else the tab it was opened from, else the job being applied now.
        await loadTabJobs();
        let uid = sender.tab ? (applyingTab[sender.tab.id] || tabJob[sender.tab.id] || fpJobIn(sender.tab.url)) : undefined;
        if (!uid && sender.tab?.openerTabId) uid = applyingTab[sender.tab.openerTabId] || tabJob[sender.tab.openerTabId];
        if (uid && sender.tab) { applyingTab[sender.tab.id] = uid; rememberTabJob(sender.tab.id, uid); }
        return api("/api/autofill", { method: "POST", body: JSON.stringify({ ...msg.payload, uid: uid || "" }) });
      }
      case "jf-tgpro":  // new posts of the Freshershunt Pro channel (tgwatch.js on Telegram Web) -> the app
        return api("/api/pro/ingest", { method: "POST", body: JSON.stringify({ messages: msg.messages }) }).catch((e) => ({ error: String(e.message || e) }));
      case "jf-resume": {
        const t = sender.tab;
        const uid = t ? (applyingTab[t.id] || tabJob[t.id] || fpJobIn(t.url || "") || (t.openerTabId && (applyingTab[t.openerTabId] || tabJob[t.openerTabId]))) : null;
        return resumeBase64(uid || null);
      }
      case "jf-resume-done": {
        const t = sender.tab;
        const uid = t ? (applyingTab[t.id] || tabJob[t.id] || (t.openerTabId && (applyingTab[t.openerTabId] || tabJob[t.openerTabId]))) : null;
        if (uid) await report("step", uid, `Resume: ${msg.tailored ? "tailored" : "master"} resume ${msg.shown ? "attached" : "offered, not confirmed by the form"} (${msg.host})`);
        return { ok: true };
      }
      case "jf-fill-tab":
        return fillTab(msg.tabId, msg.overwrite);
      case "jf-status":
        return api("/api/profile");
      case "jf-live": // popup: is live Easy Apply on, what is it doing
        return api("/api/autoapply");
      case "jf-live-set": // popup: turn live Easy Apply on / off
        return api("/api/autoapply/live", { method: "POST", body: JSON.stringify({ on: !!msg.on }) });
      case "jf-applied":
        return api("/api/application", { method: "POST", body: JSON.stringify({ uid: msg.uid, status: "applied" }) });
      case "jf-server":
        return { server: await serverUrl() };
      case "jf-autoapply-start": // from the app page (via bridge.js)
        return runQueue(msg.start);
      case "jf-reload": // from the app page: reload this extension (after an update of the files)
        setTimeout(() => chrome.runtime.reload(), 300);
        return { ok: true };
      case "jf-set-token": // from the app page: the signed-in user's token
        await chrome.storage.local.set({ token: msg.token });
        return { ok: true };
      case "jf-ping":
        return { running, waRunning, naukriRunning, naukriSweep: (await chrome.storage.local.get("naukriSweep")).naukriSweep || null };
      case "jf-naukri-sweep": // from the app page: read Naukri searches in this browser (free)
        return runNaukriSweep();
      case "jf-whatsapp-send": // from the app page: [{uid, phone, text}]
        return runWhatsApp(msg);
      case "jf-command": // Continue / Skip / Stop from the panel in the job tab
        return api("/api/autoapply/command", { method: "POST", body: JSON.stringify({ action: msg.action }) });
      default:
        return null;
    }
  })()
    .then((data) => sendResponse({ ok: true, data }))
    .catch((err) => sendResponse({ ok: false, error: String(err.message || err) }));
  return true;
});

chrome.commands.onCommand.addListener(async (command) => {
  if (command !== "fill-page") return;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (tab?.id) fillTab(tab.id, false).catch(() => {});
});
