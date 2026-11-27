// FresherPilot Cloud: reads job sources, AI-checks new jobs with your Groq keys and sends Telegram alerts,
// all on Cloudflare, so alerts keep coming while the laptop is off.
//
// Hand-over with the laptop app: the app sends a heartbeat every few minutes. While it's fresh, the Worker
// doesn't read any source (the app does, with more boards); it only sends the app's alerts (one place for
// "never alert the same job twice") and answers the Telegram buttons. When the laptop is quiet for 15 min,
// the Worker reads Telegram, LinkedIn (lightly), company career pages and Naukri (Apify) itself.
// When the app is back it pulls the jobs found meanwhile and the button taps (/api/jobs, /api/actions).
//
// Free plan limits respected: one source step per minute, at most ~45 outgoing requests per run.
// Config (prompts, searches, rules) is made from the laptop app's own settings by cloud/deploy.py.
import CONFIG from "./config.json";
import { handleApp } from "./dashboard.js";
import { applyRoute, applyTelegram } from "./applybot.js";

const UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36";
const LAPTOP_QUIET_MS = 15 * 60 * 1000;
const MAX_ALERTS_PER_RUN = 6;
const DAY = 86400 * 1000;

// ---------------------------------------------------------------- small helpers

class Budget {  // free plan: 50 subrequests per invocation
  constructor(max = 45) { this.left = max; }
  async fetch(url, init) {
    if (this.left <= 0) throw new Error("subrequest budget used");
    this.left--;
    return fetch(url, init);
  }
}

const now = () => Date.now();
const norm = (s) => String(s ?? "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
const decode = (s) => String(s ?? "")
  .replace(/<br\s*\/?>/gi, "\n").replace(/<\/p>/gi, "\n").replace(/<[^>]+>/g, " ")
  .replace(/&nbsp;/g, " ").replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">")
  .replace(/&quot;/g, '"').replace(/&#39;|&#x27;|&apos;/g, "'")
  .replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(+n)).replace(/&#x([0-9a-f]+);/gi, (_, n) => String.fromCodePoint(parseInt(n, 16)))
  .replace(/[ \t\r\f\v]+/g, " ").replace(/ *\n */g, "\n").trim();
const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const daysAgo = (iso) => { const t = Date.parse(iso || ""); return Number.isFinite(t) ? Math.max(0, Math.floor((now() - t) / DAY)) : null; };
const host = (u) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return ""; } };

// ---------------------------------------------------------------- D1 use meter
// D1 free plan (per day, reset 00:00 UTC): 5M rows read, 100k rows written. Nov 5 2026 the reader's known-ID list
// read >5M rows and blocked D1 for the rest of the day. Every query now goes through this meter (D1's own
// meta.rows_read / rows_written); the totals are saved per UTC day in state "d1_use" and shown in /status.
const D1_READ_LIMIT = 5_000_000, D1_WRITE_LIMIT = 100_000;
const D1_SOFT = 0.6;  // above 60% of a daily limit: only the essential work runs (no reader known-list, fewer checks)
const USE = { r: 0, w: 0 };
const addUse = (m) => { if (m) { USE.r += m.rows_read || 0; USE.w += m.rows_written || 0; } };
function metered(db) {
  if (db.__metered) return db;
  const wrap = (st) => ({
    __raw: st,
    bind: (...a) => wrap(st.bind(...a)),
    all: async () => { const r = await st.all(); addUse(r.meta); return r; },
    run: async () => { const r = await st.run(); addUse(r.meta); return r; },
    first: async (col) => {
      const r = await st.all();
      addUse(r.meta);
      const row = (r.results || [])[0] ?? null;
      return col ? (row ? row[col] : null) : row;
    },
  });
  return { __metered: true, prepare: (sql) => wrap(db.prepare(sql)),
           batch: async (stmts) => { const res = await db.batch(stmts.map((x) => x.__raw || x)); res.forEach((x) => addUse(x.meta)); return res; } };
}
const utcDay = () => new Date().toISOString().slice(0, 10);
let lastFlush = Date.now();  // a fresh isolate waits too (starting at 0 made every new isolate flush on its first request)
async function flushUse(env) {  // one small write: today's totals += what this isolate used
  if (!USE.r && !USE.w) return;
  // Nov 22: the meter used to write after EVERY request (64k of the 100k daily writes were the meter itself, from the
  // 8 s Claude-link poll + the readers' calls). Now it waits until there is something worth saving: 2 min or a bigger use.
  if (USE.w < 30 && USE.r < 20000 && now() - lastFlush < 120000) return;
  lastFlush = now();
  const r = USE.r, w = USE.w;
  USE.r = 0; USE.w = 0;
  try {
    const day = utcDay();
    await env.DB.prepare(`INSERT INTO state (k, v) VALUES ('d1_use', json_object('day', ?1, 'r', ?2, 'w', ?3))
      ON CONFLICT(k) DO UPDATE SET v = CASE WHEN json_extract(v, '$.day') = ?1
        THEN json_object('day', ?1, 'r', json_extract(v, '$.r') + ?2, 'w', json_extract(v, '$.w') + ?3)
        ELSE json_object('day', ?1, 'r', ?2, 'w', ?3) END`).bind(day, r, w).run();
  } catch (_) { /* D1 down: nothing to save */ }
}
async function d1Use(env) {
  const u = await getState(env, "d1_use", null);
  return u && u.day === utcDay() ? u : { day: utcDay(), r: 0, w: 0 };
}
const d1Tight = (u) => u.r > D1_SOFT * D1_READ_LIMIT || u.w > D1_SOFT * D1_WRITE_LIMIT;

async function getState(env, k, dflt = null) {
  const r = await env.DB.prepare("SELECT v FROM state WHERE k = ?").bind(k).first();
  return r ? JSON.parse(r.v) : dflt;
}
async function setState(env, k, v) {
  // WHERE ...: an unchanged value (ai_lock 0 -> 0, same heartbeat...) writes nothing
  await env.DB.prepare("INSERT INTO state (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v WHERE v IS NOT excluded.v").bind(k, JSON.stringify(v)).run();
}

// ---------------------------------------------------------------- same rules as the laptop app

function titleExcluded(title) {  // llm_filter.title_excluded
  let t = " " + String(title || "").toLowerCase().replace(/[(),|/]/g, " ") + " ";
  t = t.replace(/\s+/g, " ");
  const onStack = (CONFIG.on_stack_words || []).some((w) => new RegExp("(?<![a-z])" + w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).test(t));
  for (const [cat, words0] of Object.entries(CONFIG.title_exclude)) {
    let words = words0;
    if (cat === "off_stack") { if (onStack) continue; words = CONFIG.off_stack || []; }
    for (const w of words) if (t.includes(w)) return [cat, w.trim()];
  }
  if (new RegExp(CONFIG.title_architect).test(t)) return ["too_senior", "architect"];
  if (!onStack && !new RegExp(CONFIG.title_soft_skip).test(t)) {
    for (const [cat, words] of Object.entries(CONFIG.title_exclude_soft || {}))
      for (const w of words) if (new RegExp("(?<![a-z])" + w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).test(t)) return [cat, w.trim()];
  }
  const m = String(title || "").match(new RegExp(CONFIG.title_years, "i"));
  if (m && parseFloat(m[1]) >= CONFIG.title_years_min) return ["needs_experience", m[0]];
  const lv = CONFIG.title_level ? String(title || "").match(new RegExp(CONFIG.title_level)) : null;  // Wipro "DEVELOPER L3": L3+ = experienced
  if (lv) return ["needs_experience", lv[0]];
  return null;
}

// llm_filter.ai_reads_years_posts: a post that lists years ("3-5 yrs") is no longer rejected free: the AI (facts.fresh) reads it,
// unless the title says Senior/Lead/... or the setting is off (a keyword list misses rewordings such as "0 experience allowed").
function aiReadsYearsPosts(job) {
  if (CONFIG.skilled_freshers === false) return false;
  if (/\b(?:senior|sr|lead|principal|staff|head|director|manager|architect)\b/i.test(String(job.title || ""))) return false;
  return String(job.description || "").length >= 80;
}

function blockedCompany(company) {  // llm_filter.blocked_company: all words of an entry appear in the name
  const have = new Set(String(company || "").toLowerCase().match(/[a-z0-9]+/g) || []);
  for (const e of CONFIG.blocked_companies || []) {
    const w = String(e).toLowerCase().match(/[a-z0-9]+/g) || [];
    if (w.length && w.every((x) => have.has(x))) return e;
  }
  return "";
}

function boardReject(job) {  // llm_filter._board_reject (stretch jobs off)
  const blocked = blockedCompany(job.company);
  if (blocked) return ["blocked_company", `Blocked company: ${blocked}`];
  const words = titleExcluded(job.title);
  if (words) return words;
  const level = String(job.experience || "");
  if (job.source === "LinkedIn" && /director|executive/i.test(level)) return ["too_senior", "LinkedIn level"];
  // Never alerted anyway (older than posted_within_days): skip the AI. Nov 5: ~3 of 4 Naukri feed items were
  // recruiter-refreshed listings 15-30+ days old (109 approved-but-old in a day).
  if (job.posted_days != null && +job.posted_days > CONFIG.posted_within_days) return ["too_old", `posted ${job.posted_days} days ago`];
  const m = level.match(/^\s*(\d+(?:\.\d+)?)\s*(?:-\s*\d+\s*|\+\s*)years/i);
  if (m && parseFloat(m[1]) >= CONFIG.reject_from_years + (CONFIG.stretch_jobs ? 1 : 0)) {
    if (aiReadsYearsPosts(job)) return null;  // the AI reads the post: "3-5 yrs" may still welcome freshers
    return ["needs_experience", level];
  }
  // Nov 16: the post itself states PRE_AI_YEARS_MIN+ years and nothing welcomes freshers: decide() rejects it after the AI
  // call anyway (llm_filter._board_reject has the same rule; back-test: 34% of AI-checked jobs skip the AI)
  if (!/^\s*0(?:\.\d+)?\s*(?:-|–|to)\s*\d/.test(level)) {
    const ey = explicitYears(job.description);
    if (ey !== null && ey >= 3 && !FRESH_TEXT.test(String(job.description || "")) && !FRESH_TITLE.test(String(job.title || "")))
      return ["needs_experience", `The post asks for ${ey}+ years`];
  }
  return null;
}

const EMP = { ft: "full_time", intern: "internship", intern_ft: "internship_then_full_time", contract: "contract", part: "part_time", freelance: "freelance", unclear: "unclear" };
const SEN = { entry: "entry", mid: "mid", senior: "senior", lead: "lead_or_manager", unclear: "unclear" };
const ROLE = { dev: "software_development", aiml: "ai_ml_data", devops: "devops_sre_cloud", qa_auto: "qa_automation", qa_manual: "qa_manual", support: "it_support", bpo: "customer_support_bpo", sales: "sales_marketing", non_sw: "non_software_engineering", other: "other_non_developer" };
const ALLOWED_ROLES = new Set(["software_development", "ai_ml_data", "devops_sre_cloud", "qa_automation"]);

function decide(f, job) {  // llm_filter.decide
  const freshers = !!f.freshers_welcome, years = f.min_years_required, level = String(job.experience || "");
  const platformMin = level.match(/^\s*(\d+)\s*-\s*\d+\s*years/i);
  if (["internship", "internship_then_full_time"].includes(f.employment_type) || /internship/i.test(level)) return ["reject", "internship"];
  if (!["full_time", "unclear"].includes(f.employment_type)) return ["reject", "not_full_time"];
  const rf = CONFIG.reject_from_years;
  const low = typeof years === "number" && years < rf;
  // Nov 14: the AI's "evidence" counts only when it speaks of years or seniority (llm_filter.decide)
  const evReal = /\d+\s*\+?\s*(?:-|\u2013|to)?\s*\d*\s*(?:years?|yrs?)|\bsenior\b|\blead\b|principal|experienced|expert|seasoned|mid[- ]level/i.test(String(f.experience_evidence || ""));
  const guess = ["mid", "senior"].includes(f.seniority) && (years === null || years === undefined) && !evReal &&
    !/senior|lead|principal|staff|manager|head|architect|\b(?:ii|iii|iv|2|3|4)\s*$/i.test(String(job.title || ""));  // model's guess from a short post: let the fit check judge
  if (!["entry", "unclear"].includes(f.seniority) && !guess && !(f.seniority === "mid" && (freshers || low))) return ["reject", "too_senior"];
  if (/director|executive/i.test(level)) return ["reject", "too_senior"];
  // Nov 14 (later): "Mid-Senior" rejects unless freshers are welcome or years < the limit (llm_filter.decide: IBM sent experienced roles)
  const freshOk = freshers && (String(f.experience_evidence || "").trim() || FRESH_TEXT.test(String(job.description || "")) || FRESH_TITLE.test(String(job.title || "")));
  if (/mid-senior/i.test(level) && !(freshOk || low)) return ["reject", "too_senior"];
  if (f.needs_postgrad) return ["reject", "needs_postgrad"];  // required Master's/PhD (llm_filter.decide)
  if (!ALLOWED_ROLES.has(f.role_type)) return ["reject", f.role_type === "non_software_engineering" ? "non_software_engineering" : "non_developer"];
  const ey = /^\s*0(?:\.\d+)?\s*(?:-|\u2013|to)\s*\d/.test(level) ? null : explicitYears(job.description);
  if (ey !== null && !FRESH_TEXT.test(String(job.description || "")) && !FRESH_TITLE.test(String(job.title || "")) &&
      !(freshers && String(f.experience_evidence || "").trim())) return ["reject", "needs_experience"];  // the text states 2+ years, nothing welcomes freshers
  if (!freshers) {
    if (typeof years === "number" && years >= rf) return ["reject", "needs_experience"];
    if (platformMin && parseInt(platformMin[1], 10) >= rf) return ["reject", "needs_experience"];
    // the post says "N+ years" and the AI missed it (llm_filter.explicit_years); fresher-titled posts are left to the AI
    if (!low && ey !== null && !/fresher|trainee|graduate|entry|junior|intern|campus|apprentice/i.test(String(job.title || ""))) return ["reject", "needs_experience"];
  }
  return ["keep", "ok"];
}

const YEARS_RE = /(\d+(?:\.\d+)?)\s*\+?\s*(?:(?:-|–|to)\s*(\d+(?:\.\d+)?))?\s*\+?\s*(?:years?|yrs?)\b/gi;
const YEARS_SOFT = /less than|up to|upto|under|below|maximum|max\.?|within|preferred|desirable|good to have|nice to have|a plus|bonus|warrant|guarantee|duration|contract of|bond|service agreement|since|founded|established|over the (?:last|past)|for the (?:last|past)|over|more than|collective|anniversar|history|legacy|decades?|we have|we've|\bage\b/i;
// llm_filter.has_fresher_text: "freshers_welcome" is trusted only when the post's own words show it (PMGlide FDE: AI said fresh with no evidence, text said 5+ years)
const FRESH_TEXT = /fresher|fresh graduate|new grad|recent graduates?|0\s*(?:-|\u2013|to)\s*[12](?:\.\d)?\+?\s*(?:years|yrs|year)|no (?:prior |previous |relevant )?experience|experience (?:is )?(?:not|isn.t) (?:required|necessary|needed)|entry[- ]level|campus|trainee|graduate engineer|early career|class of 20|20\d\d (?:batch|graduates?|grads)|(?:batch|passing out|pass[- ]?out) (?:of )?20\d\d|year of (?:graduation|passing)|0 experience/i;
const FRESH_TITLE = /fresher|trainee|graduate|entry|junior|intern|campus|apprentice|early career/i;
function explicitYears(text) {  // llm_filter.explicit_years: smallest "N years" experience the text requires (>= 2), else null
  const t = String(text || "").replace(/\s+/g, " ");
  const found = [];
  for (const m of t.matchAll(YEARS_RE)) {
    let lo = parseFloat(m[1]);
    const before = t.slice(Math.max(0, m.index - 40), m.index), after = t.slice(m.index + m[0].length, m.index + m[0].length + 60);
    if (!/experience|exp\b|at least|atleast|minimum|required|requires|hands.?on|professional|industry|relevant|in (?:a |an )?\w+ (?:role|field)|as a/i.test(before + " " + after)) continue;
    if (YEARS_SOFT.test(before.slice(-25)) || /^\W{0,3}\(?\s*(?:preferred|desirable|plus|good to have|nice to have|optional)/i.test(after)) continue;
    if (/preferred|desirable|good to have|nice to have|bonus/i.test(before.slice(-70)) && !/minimum|required|must/i.test(before.slice(-70))) continue;
    const pre = before.match(/(\d+(?:\.\d+)?)\s*(months?|mos?)?\s*(?:-|\u2013|to)?\s*$/i);  // a range with a lost dash: the lower bound counts
    if (pre) { const low = parseFloat(pre[1]) / (pre[2] ? 12 : 1); if (low < lo) lo = low; }
    if (lo < 2 || lo > 15) continue;
    found.push(lo);
  }
  return found.length ? Math.min(...found) : null;
}

// visited._loose_keys: the same job from another board / a repost has the same keys
const COMPANY_NOISE = new Set(CONFIG.company_noise), NO_COMPANY = new Set(CONFIG.no_company), TITLE_NOISE = new Set(CONFIG.title_noise);
async function looseKeys(job) {
  const keys = [];
  const company = String(job.company || "");
  const words = norm(company.replace(/@/g, " ")).split(" ").filter((w) => w && !COMPANY_NOISE.has(w));
  const core = words.join(" ") || norm(company);
  const t = String(job.title || "").replace(/\([^)]*\)|\[[^\]]*\]/g, " ");
  const tcore = [...new Set(norm(t).split(" ").filter((w) => w && !TITLE_NOISE.has(w)))].sort().join(" ");
  if (!NO_COMPANY.has(norm(company)) && core && tcore) keys.push(`fz:${core}|${tcore}`);
  const desc = norm(job.description);
  if (desc.length >= 300) {
    const h = await crypto.subtle.digest("SHA-1", new TextEncoder().encode(desc));
    keys.push("ds:" + [...new Uint8Array(h)].map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 20));
  }
  return keys;
}
const uidOf = (job) => `${job.source}:${job.id}`;

const REMOTE = new RegExp(CONFIG.remote_regex, "i");
const NATIONWIDE = new RegExp(CONFIG.nationwide_regex || "$^", "i");
const FOREIGN = CONFIG.foreign_regex ? new RegExp(CONFIG.foreign_regex, "i") : null;
function inWantedLocation(job) {  // apify_jobs.in_wanted_location: unknown / "India"-only locations stay
  const words = CONFIG.city_words || [];
  const loc = String(job.location || "").toLowerCase();
  if (!words.length && !CONFIG.remote_ok) return !(FOREIGN && FOREIGN.test(loc) && !loc.includes("india"));  // anywhere in India
  if (!loc.trim() || ["india", "in"].includes(loc.trim().replace(/^[ ,]+|[ ,]+$/g, ""))) return true;
  // "United States, Remote" / "Berlin, Remote" is not remote for you (apify_jobs._FOREIGN, back-tested)
  if (FOREIGN && FOREIGN.test(loc) && !loc.includes("india") && !words.some((w) => loc.includes(w))) return false;
  if (CONFIG.remote_ok && REMOTE.test(loc)) return true;
  if (NATIONWIDE.test(loc)) return true;  // "PAN India", "Across India", "Virtual Drive": open to every city
  return words.some((w) => loc.includes(w));
}

// ---------------------------------------------------------------- storing what was read

async function addJobs(env, jobs) {
  if (!jobs.length) return 0;
  const ids = jobs.map(uidOf);
  const known = new Set();
  for (let i = 0; i < ids.length; i += 90) {
    const part = ids.slice(i, i + 90);
    const rows = await env.DB.prepare(`SELECT id FROM seen WHERE id IN (${part.map(() => "?").join(",")})`).bind(...part).all();
    rows.results.forEach((r) => known.add(r.id));
  }
  const fresh = jobs.filter((j) => !known.has(uidOf(j)));
  if (!fresh.length) return 0;
  const t = now();
  const stmts = [];
  for (const j of fresh) {
    const rej = !inWantedLocation(j) ? ["other_city", j.location] : boardReject(j);
    stmts.push(env.DB.prepare("INSERT OR IGNORE INTO seen (id, at) VALUES (?, ?)").bind(uidOf(j), t));
    stmts.push(env.DB.prepare(`INSERT OR IGNORE INTO jobs (id, source, title, company, location, experience, url, blog_url, posted,
      posted_days, description, work_type, status, category, reason, found_at, within_min, apply_mode) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`).bind(
      uidOf(j), j.source, j.title, j.company || "", j.location || "", j.experience || "", j.url || "", j.blog_url || "",
      j.posted || "", j.posted_days ?? null, (j.description || "").slice(0, 8000), j.work_type || "",
      rej ? "reject" : "new", rej ? rej[0] : null, rej ? `Rule: ${rej[1]}` : null, t, j.posted_within_min ?? null, j.apply_mode || null));
  }
  await env.DB.batch(stmts);
  return fresh.length;
}

// ---------------------------------------------------------------- sources

// Telegram channels (t.me/s/<name> web preview) + job-blog links resolved to the official apply link.
const LABELS = {
  company: /^\W*(?:company(?: name)?|organi[sz]ation|employer|hiring company)\s*[:\-–]\s*(.+)$/i,
  title: /^\W*(?:role|job role|profile|position|post|designation|job title|title|opening|exam|hiring test)\s*[:\-–]\s*(.+)$/i,  // exam: TCS NQT-style hiring tests
  experience: /^\W*(?:experience|exp|eligibility|batch|qualification)\s*[:\-–]\s*(.+)$/i,
  location: /^\W*(?:location|job location|place)\s*[:\-–]\s*(.+)$/i,
};
const PROMO = new RegExp(CONFIG.tg_promo, "i"), JOBWORD = new RegExp(CONFIG.tg_jobword, "i");
const AD_LINK = new RegExp(CONFIG.tg_ad_link, "i"), SKIP_LINK = new RegExp(CONFIG.tg_skip_link, "i");
const BLOG_HOSTS = CONFIG.blog_hosts, SHORTENERS = CONFIG.shorteners;
const isBlog = (u) => BLOG_HOSTS.some((b) => host(u) === b || host(u).endsWith("." + b));

function parsePost(text, links) {
  const apply = links.filter((u) => u.startsWith("http") && !SKIP_LINK.test(u));
  if (!apply.length) return null;
  const lines = [];
  for (let ln of text.split("\n").map((l) => l.replace(/^[\s•*\-–]+|[\s•*\-–]+$/g, ""))) {
    if (!/[A-Za-z0-9]/.test(ln)) continue;
    if (lines.length && lines[lines.length - 1].endsWith(":") && lines[lines.length - 1].length < 30) lines[lines.length - 1] += " " + ln;
    else lines.push(ln);
  }
  if (!lines.length) return null;
  const lab = (k) => { for (const l of lines) { const m = l.match(LABELS[k]); if (m && !m[1].toLowerCase().startsWith("http")) return m[1].trim(); } return ""; };
  let company = lab("company"), title = lab("title");
  if (!(company && title) && (PROMO.test(lines.slice(0, 3).join(" ")) || !JOBWORD.test(text))) return null;
  const head = lines[0];
  const m = head.match(/^([A-Z0-9][\w&.,'\- ]{1,50}?)\s+(?:is\s+)?(?:hiring|recruiting|off[\s-]?campus(?: drive)?|recruitment|careers?)\b[\s\S]*?[–|:\-]?\s*([^!\n|]{3,80})?$/i);
  if (m) { company = company || m[1].trim(); if (!title && m[2] && !/^(freshers?|apply|apply now|now)$/i.test(m[2].trim())) title = m[2].trim(); }
  if (!title) title = head.replace(/\b(apply now|apply link|hurry)\b.*$/i, "").replace(/^[\s\-–:|!]+|[\s\-–:|!]+$/g, "") || head;
  return { title: title.replace(/^[\s,\-–:|!]+|[\s,\-–:|!]+$/g, "").slice(0, 120), company: (company || "Unknown").slice(0, 80),
           experience: lab("experience") || "Not specified", location: lab("location"), url: apply[0] };
}

async function unshorten(b, url) {
  if (!SHORTENERS.includes(host(url))) return url;
  try { const r = await b.fetch(url, { headers: { "User-Agent": UA }, redirect: "follow" }); r.body?.cancel(); return r.url || url; }
  catch { return url; }
}

async function resolveBlog(b, url) {
  try {
    const r = await b.fetch(url, { headers: { "User-Agent": UA } });
    if (!r.ok) return null;
    if (!isBlog(r.url)) return { url: r.url, description: "" };
    const html = await r.text();
    let official = "", fallback = "";
    for (const m of html.matchAll(/<a\s[^>]*href="(https?:\/\/[^"]+)"[^>]*>([\s\S]*?)<\/a>/gi)) {
      const href = m[1], text = decode(m[2]);
      if (isBlog(href) || /t\.me\/|telegram|whatsapp|instagram|youtube|youtu\.be|facebook|twitter|x\.com\/|linkedin\.com\/(company|in)\/|play\.google|apps\.apple|#/i.test(href)) continue;
      if (/official (portal|page|site|link|website)|apply (on|at|via|for)\b.*official|^apply( here| now| link|\b)/i.test(text)) { official = href; break; }
      if (!fallback && /\bapply\b/i.test(text)) fallback = href;
    }
    const body = html.replace(/<(script|style|nav|footer|aside|header|form)[\s\S]*?<\/\1>/gi, " ");
    const paras = [...body.matchAll(/<(h2|h3|p|li|td)[^>]*>([\s\S]*?)<\/\1>/gi)].map((m) => decode(m[2])).filter(Boolean);
    return { url: official || fallback || url, description: paras.join("\n").slice(0, 5000) };
  } catch { return null; }
}

// Telegram every minute without parsing the page each time (the free plan allows ~10 ms CPU per run): look only
// at the newest post number; read the channel fully when it changed, and at least every 30 min anyway.
async function telegramChanged(env, b) {
  const st = await getState(env, "tg_quick", { last: {}, full: 0 });
  let changed = now() - (st.full || 0) > 30 * 60 * 1000;
  for (const raw of CONFIG.telegram_channels) {
    const name = raw.replace(/^(https?:\/\/)?(www\.)?(t|telegram)\.me\/(s\/)?/, "").replace(/^@/, "").split(/[/?]/)[0];
    if (!name) continue;
    const r = await b.fetch(`https://t.me/s/${name}`, { headers: { "User-Agent": UA } });
    if (!r.ok) continue;
    const html = await r.text();
    const i = html.lastIndexOf(`data-post="${name}/`);
    const newest = i < 0 ? 0 : parseInt(html.slice(i + name.length + 12, i + name.length + 24), 10) || 0;
    if (newest && newest !== (st.last || {})[name]) { changed = true; st.last = { ...(st.last || {}), [name]: newest }; }
  }
  st.checked = now();
  if (changed) st.full = now();
  await setState(env, "tg_quick", st);
  return changed;
}

async function srcTelegram(env, b) {
  const jobs = [];
  for (const raw of CONFIG.telegram_channels) {
    const name = raw.replace(/^(https?:\/\/)?(www\.)?(t|telegram)\.me\/(s\/)?/, "").replace(/^@/, "").split(/[/?]/)[0];
    if (!name) continue;
    const r = await b.fetch(`https://t.me/s/${name}`, { headers: { "User-Agent": UA } });
    if (!r.ok) continue;
    const html = await r.text();
    const posts = html.split('class="tgme_widget_message_wrap').slice(1);
    const parsed = [];
    for (const p of posts) {
      const post = (p.match(/data-post="([^"]+)"/) || [])[1];
      const body = (p.match(/<div class="tgme_widget_message_text[^"]*"[^>]*>([\s\S]*?)<\/div>/) || [])[1];
      if (!post || !body) continue;
      const when = (p.match(/<time[^>]*datetime="([^"]+)"/) || [])[1] || "";
      if (when && now() - Date.parse(when) > CONFIG.catchup_days * DAY) continue;
      const text = decode(body).normalize("NFKC");
      const links = [...new Set([...body.matchAll(/href="([^"]+)"/g)].map((m) => decode(m[1])).concat(text.match(/https?:\/\/\S+/g) || []))];
      const f = parsePost(text, links);
      if (f) parsed.push({ id: `tg:${post}`, source: "Telegram", ...f, posted: when, posted_days: daysAgo(when),
                           description: `${text}\n\n(Posted in Telegram channel @${name}: https://t.me/${post})`, name });
    }
    // only new posts get their links opened
    const ids = parsed.map(uidOf);
    const known = new Set();
    if (ids.length) {
      const rows = await env.DB.prepare(`SELECT id FROM seen WHERE id IN (${ids.map(() => "?").join(",")})`).bind(...ids).all();
      rows.results.forEach((x) => known.add(x.id));
    }
    for (const j of parsed.filter((x) => !known.has(uidOf(x))).slice(0, 6)) {
      const postUrl = await unshorten(b, j.url);
      if (AD_LINK.test(postUrl)) { jobs.push({ ...j, title: "(ad)", status: "ad" }); continue; }
      j.url = postUrl;
      if (isBlog(postUrl) && (await env.DB.prepare("SELECT 1 x FROM seen WHERE id = ?").bind(`blogurl:${postUrl}`).first())) {
        jobs.push({ ...j, title: "(ad)", status: "ad" });  // already read from the blog hours ago (alerted once): remember it as seen
        continue;
      }
      if (isBlog(postUrl)) {
        const blog = await resolveBlog(b, postUrl);
        if (blog) {
          const official = await unshorten(b, blog.url || postUrl);
          if (AD_LINK.test(official)) { jobs.push({ ...j, title: "(ad)", status: "ad" }); continue; }
          j.blog_url = postUrl;
          j.url = official;
          if (blog.description) j.description = j.description.replace("\n\n(Posted in", `\n\nJob details:\n${blog.description}\n\n(Posted in`);
        }
      }
      jobs.push(j);
    }
  }
  // ads: remembered as seen (never opened again) but not stored as jobs
  const ads = jobs.filter((j) => j.status === "ad");
  if (ads.length) await env.DB.batch(ads.map((j) => env.DB.prepare("INSERT OR IGNORE INTO seen (id, at) VALUES (?, ?)").bind(uidOf(j), now())));
  return addJobs(env, jobs.filter((j) => j.status !== "ad"));
}

// FreshersHunt blog (WordPress REST API), read every minute. Measured Nov 14 2026: the blog publishes each drive HOURS before
// the Telegram channel re-posts it (the channel is an hourly drip, ~1 post at :00-:10 IST; IBM Associate System Engineer: blog
// 04:53 UTC, Telegram 06:59; Capgemini / Accenture +7.5 h; ServiceNow +9 h). Jobs are stored like Telegram ones (source
// "Telegram", id "blog:<post id>"); the later Telegram repost of the same blog link is dropped in srcTelegram (seen "blogurl:<link>").
const BLOG_API = "https://freshershunt.in/wp-json/wp/v2/posts?per_page=15&_fields=id,date_gmt,link,title";
const BLOG_TYPE = /\b(off[\s-]?campus|internship|work from home|apprentice(?:ship)?|graduate|young|recruitment|hiring|careers?|associate|trainee|software|senior|junior|entry|fresher|engineer|developer|analyst|hackathon|codevita|hackquest)\b/i;
const BLOG_CITY = /\b(bengaluru|bangalore|hyderabad|pune|mumbai|chennai|gurgaon|gurugram|noida|delhi|kolkata|ahmedabad|jaipur|kochi|coimbatore|indore|chandigarh|remote|work from home|pan india|multiple cities|\d+ cities)\b/gi;
const BLOG_MAX_AGE = 36 * 3600 * 1000;

function blogJob(p, blog) {
  const raw = decode(p.title.rendered).replace(/\s*[\u2014\u2013-]\s*Apply Now\s*$/i, "").trim();
  const segs = raw.split("|").map((x) => x.trim()).filter(Boolean);
  const head = segs[0] || raw;
  const m = head.match(BLOG_TYPE);
  const company = ((m && m.index > 0 ? head.slice(0, m.index) : head.split(" ")[0]) || "").trim() || "Unknown";
  let role = head.slice(company.length).trim();
  const bare = role.replace(/\b20\d\d\b/g, "").trim();
  if (!bare || /^(off[\s-]?campus( drive)?|internship|work from home|careers?|hiring|recruitment)$/i.test(bare)) role = segs[1] || role || raw;
  else if (segs[1]) role += " | " + segs[1];
  const body = blog && blog.description ? blog.description : "";
  const cities = [...new Set([...(raw + " " + body.slice(0, 800)).matchAll(BLOG_CITY)].map((x) => x[1]))];
  const when = p.date_gmt + "Z";
  return {
    id: `blog:${p.id}`, source: "Telegram", title: role.slice(0, 120), company: company.slice(0, 80), experience: "Not specified",
    location: cities.join(", ") || "India", url: (blog && blog.url) || p.link, blog_url: p.link, posted: when, posted_days: daysAgo(when),
    description: `${raw}\n\nJob details:\n${body}\n\n(Posted on the FreshersHunt blog: ${p.link})`,
  };
}

async function srcBlog(env, b) {
  const r = await b.fetch(BLOG_API, { headers: { "User-Agent": UA } });
  if (!r.ok) return 0;
  const posts = await r.json();
  if (!Array.isArray(posts) || !posts.length) return 0;
  const ids = posts.map((p) => `Telegram:blog:${p.id}`);
  const have = new Set((await env.DB.prepare(`SELECT id FROM seen WHERE id IN (${ids.map(() => "?").join(",")})`).bind(...ids).all()).results.map((x) => x.id));
  const init = await getState(env, "blog_init", 0);
  const skip = [], fresh = [];
  for (const p of posts) {
    if (have.has(`Telegram:blog:${p.id}`)) continue;
    const age = now() - Date.parse(p.date_gmt + "Z");
    // first run: only posts of the last 90 min count (older ones were already alerted through Telegram)
    if (age > BLOG_MAX_AGE || (!init && age > 90 * 60000)) skip.push(p); else fresh.push(p);
  }
  if (skip.length) await env.DB.batch(skip.map((p) => env.DB.prepare("INSERT OR IGNORE INTO seen (id, at) VALUES (?, ?)").bind(`Telegram:blog:${p.id}`, now())));
  if (!init) await setState(env, "blog_init", now());
  const jobs = [];
  for (const p of fresh.slice(0, 3)) {  // 3 per minute: each opens one page; the rest next minute
    const blog = await resolveBlog(b, p.link);
    const official = blog ? await unshorten(b, blog.url || p.link) : p.link;
    if (AD_LINK.test(official)) { await env.DB.prepare("INSERT OR IGNORE INTO seen (id, at) VALUES (?, ?)").bind(`Telegram:blog:${p.id}`, now()).run(); continue; }
    const job = blogJob(p, blog ? { ...blog, url: official } : null);
    jobs.push(job);
    await env.DB.prepare("INSERT OR IGNORE INTO seen (id, at) VALUES (?, ?)").bind(`blogurl:${p.link}`, now()).run();
  }
  return addJobs(env, jobs);
}

// LinkedIn guest search: one title x city per step, newest first, since that search was last read.
async function srcLinkedIn(env, b) {
  if (now() < (await getState(env, "li_backoff", 0))) return 0;
  const searches = CONFIG.li_searches;
  const i = (await getState(env, "li_i", 0)) % searches.length;
  const [q, place] = searches[i];
  const lastAll = await getState(env, "li_last", {});
  const key = `${q}@${place}`;
  const since = lastAll[key] ? Math.min(CONFIG.catchup_days * 86400, Math.max(900, Math.round((now() - lastAll[key]) / 1000) + 300))
                             : CONFIG.posted_within_days * 86400;
  const params = new URLSearchParams({ keywords: q, location: place === "Remote" ? "India" : place, f_TPR: `r${since}`, f_JT: "F", sortBy: "DD" });
  if (place === "Remote") params.set("f_WT", "2");
  const backoff = () => setState(env, "li_backoff", now() + 20 * 60 * 1000);
  // Results are newest first: read pages until one holds a job already seen (the rest is older).
  const cards = [];
  let blocked = false;
  for (let page = 0; page < 3 && b.left > 20; page++) {
    params.set("start", String(page * 10));
    const r = await b.fetch("https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?" + params, { headers: { "User-Agent": UA, "Accept-Language": "en-US,en;q=0.9" } });
    if (r.status === 429 || r.status === 999) { blocked = true; await backoff(); break; }
    const html = r.ok ? await r.text() : "";
    const found = [];
    for (const c of html.split(/<li>/).slice(1)) {
      const id = (c.match(/urn:li:jobPosting:(\d+)/) || [])[1];
      const title = decode((c.match(/base-search-card__title[^>]*>([\s\S]*?)<\/h3>/) || [])[1]);
      if (!id || !title) continue;
      found.push({ id, title, company: decode((c.match(/base-search-card__subtitle[^>]*>([\s\S]*?)<\/h4>/) || [])[1]) || "Unknown",
                   location: decode((c.match(/job-search-card__location[^>]*>([\s\S]*?)<\/span>/) || [])[1]),
                   posted: (c.match(/<time[^>]*datetime="([^"]+)"/) || [])[1] || "" });
    }
    const ids = found.map((c) => `LinkedIn:${c.id}`);
    const known = new Set();
    if (ids.length) (await env.DB.prepare(`SELECT id FROM seen WHERE id IN (${ids.map(() => "?").join(",")})`).bind(...ids).all()).results.forEach((x) => known.add(x.id));
    cards.push(...found.filter((c) => !known.has(`LinkedIn:${c.id}`) && !cards.some((x) => x.id === c.id)));
    if (found.length < 10 || known.size) break;
  }
  const jobs = [];
  let unfinished = blocked;  // some new jobs not opened yet: keep this search's window for next time
  for (const c of cards) {
    const job = { id: c.id, source: "LinkedIn", title: c.title, company: c.company,
                  location: place === "Remote" ? remoteLoc(c.location) : c.location, posted: c.posted,
                  posted_days: daysAgo(c.posted), url: `https://www.linkedin.com/jobs/view/${c.id}/`, experience: "Not specified", description: "" };
    if (titleExcluded(c.title)) { jobs.push(job); continue; }  // rejected by its title, never opened
    if (blocked || b.left <= 12) { unfinished = true; continue; }
    const d = await b.fetch(`https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/${c.id}`, { headers: { "User-Agent": UA } });
    if (d.status === 429 || d.status === 999) { blocked = unfinished = true; await backoff(); continue; }
    if (!d.ok) { unfinished = true; continue; }
    const h = await d.text();
    job.description = decode((h.match(/show-more-less-html__markup[^>]*>([\s\S]*?)<\/div>/) || [])[1]);
    for (const it of h.matchAll(/description__job-criteria-subheader[^>]*>([\s\S]*?)<\/h3>[\s\S]*?description__job-criteria-text[^>]*>([\s\S]*?)<\/span>/g)) {
      const k = decode(it[1]).toLowerCase(), v = decode(it[2]);
      if (k.includes("seniority")) job.experience = v;
      if (k.includes("employment")) job.work_type = v;
    }
    jobs.push(job);
  }
  const added = await addJobs(env, jobs);
  if (!unfinished) {
    lastAll[key] = now();
    await setState(env, "li_last", lastAll);
    await setState(env, "li_i", i + 1);
  } else if (!blocked) await setState(env, "li_i", i + 1);  // next search; this one keeps its window
  return added;
}

// Company career pages (Greenhouse / Lever / Ashby / SmartRecruiters): 2 boards per step, India, last 3 days.
const INDIA = new RegExp(CONFIG.india_regex, "i");
async function srcCareers(env, b) {
  const pages = CONFIG.career_pages;
  let i = (await getState(env, "car_i", 0)) % pages.length;
  const jobs = [];
  for (let n = 0; n < 2; n++, i = (i + 1) % pages.length) {
    const [kind, token, name] = pages[i];
    try {
      if (kind === "greenhouse") {
        const d = await (await b.fetch(`https://boards-api.greenhouse.io/v1/boards/${token}/jobs?content=true`)).json();
        for (const j of d.jobs || []) {
          const loc = (j.location || {}).name || "";
          if (!INDIA.test(loc + " " + (j.offices || []).map((o) => o.location || o.name || "").join(" "))) continue;
          const posted = j.first_published || j.updated_at;
          jobs.push({ id: `gh:${name}:${j.id}`, source: "Careers", title: decode(j.title), company: name, location: loc, posted,
                      posted_days: daysAgo(posted), url: j.absolute_url, description: decode(decode(j.content || "")) });
        }
      } else if (kind === "lever") {
        const d = await (await b.fetch(`https://api.lever.co/v0/postings/${token}?mode=json`)).json();
        for (const j of Array.isArray(d) ? d : []) {
          const cat = j.categories || {};
          const loc = (cat.allLocations || [cat.location || ""]).join(", ");
          if (!(INDIA.test(loc) || j.country === "IN")) continue;
          const posted = j.createdAt ? new Date(j.createdAt).toISOString() : "";
          jobs.push({ id: `lv:${name}:${j.id}`, source: "Careers", title: j.text, company: name, location: loc, posted,
                      posted_days: daysAgo(posted), url: j.hostedUrl, work_type: cat.commitment || "",
                      description: [j.descriptionPlain, ...(j.lists || []).map((l) => `${l.text}: ${decode(l.content)}`), j.additionalPlain].filter(Boolean).join("\n") });
        }
      } else if (kind === "ashby") {
        const d = await (await b.fetch(`https://api.ashbyhq.com/posting-api/job-board/${token}`)).json();
        for (const j of d.jobs || []) {
          if (j.isListed === false) continue;
          const loc = [j.location, ...(j.secondaryLocations || []).map((s) => s.location)].filter(Boolean).join(", ");
          const country = ((j.address || {}).postalAddress || {}).addressCountry || "";
          if (!INDIA.test(loc + " " + country)) continue;
          jobs.push({ id: `ab:${name}:${j.id}`, source: "Careers", title: j.title, company: name, location: loc, posted: j.publishedAt,
                      posted_days: daysAgo(j.publishedAt), url: j.jobUrl, work_type: j.employmentType || "", description: j.descriptionPlain || decode(j.descriptionHtml) });
        }
      } else if (kind === "workday") {  // token "tenant|site|host" (NTT DATA = nttlimited|NTT_Careers|wd3)
        const [tenant, site, host] = token.split("|");
        const base = `https://${tenant}.${host}.myworkdayjobs.com/wday/cxs/${tenant}/${site}`;
        const d = await (await b.fetch(`${base}/jobs`, { method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ appliedFacets: {}, limit: 20, offset: 0, searchText: "India" }) })).json();
        const cand = [];
        for (const j of d.jobPostings || []) {
          const loc = j.locationsText || "";
          if (!INDIA.test(loc) && !/^\d+ Locations/.test(loc)) continue;
          const po = j.postedOn || "";
          const days = /today/i.test(po) ? 0 : /yesterday/i.test(po) ? 1 : (po.match(/(\d+)\+?\s*day/i) || [])[1] !== undefined ? Number(po.match(/(\d+)\+?\s*day/i)[1]) : null;
          if (days !== null && days > CONFIG.posted_within_days) continue;
          cand.push({ j, loc, days, path: j.externalPath || "" });
        }
        // only jobs we don't have yet get their detail page (full text for the AI): at most 6 per step
        const ids = cand.map((c) => `wd:${name}:${c.path.split("/").pop()}`);
        const have = ids.length ? new Set((await env.DB.prepare(`SELECT id FROM jobs WHERE id IN (${ids.map(() => "?").join(",")})`).bind(...ids).all()).results.map((r) => r.id)) : new Set();
        let fetched = 0;
        for (const c of cand) {
          const id = `wd:${name}:${c.path.split("/").pop()}`;
          if (have.has(id) || fetched >= 6) continue;
          fetched++;
          const det = ((await (await b.fetch(`${base}${c.path}`)).json()).jobPostingInfo) || {};
          const posted = c.days === null ? "" : new Date(Date.now() - c.days * DAY).toISOString();
          jobs.push({ id, source: "Careers", title: c.j.title, company: name, location: det.location || c.loc, posted, posted_days: c.days,
                      url: det.externalUrl || `https://${tenant}.${host}.myworkdayjobs.com/${site}${c.path}`, work_type: det.timeType || "",
                      description: decode(det.jobDescription || "").replace(/<[^>]+>/g, " ") });
        }
      } else if (kind === "smartrecruiters") {
        const d = await (await b.fetch(`https://api.smartrecruiters.com/v1/companies/${token}/postings?country=in&limit=100`)).json();
        for (const j of d.content || []) {
          const loc = [((j.location || {}).city), "India"].filter(Boolean).join(", ");
          jobs.push({ id: `sr:${name}:${j.id}`, source: "Careers", title: j.name, company: name, location: loc, posted: j.releasedDate,
                      posted_days: daysAgo(j.releasedDate), url: `https://jobs.smartrecruiters.com/${token}/${j.id}`, description: "" });
        }
      }
    } catch { /* one board failing never stops the rest */ }
  }
  await setState(env, "car_i", i);
  return addJobs(env, jobs.filter((j) => j.posted_days === null || j.posted_days <= CONFIG.posted_within_days));
}

// Internshala jobs (not internships): one keyword's first page per step; new jobs get their detail page.
async function srcInternshala(env, b) {
  const qs = CONFIG.internshala_queries;
  if (!qs.length) return 0;
  const i = (await getState(env, "is_i", 0)) % qs.length;
  await setState(env, "is_i", i + 1);
  const slug = qs[i].toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  const r = await b.fetch(`https://internshala.com/jobs/keywords-${slug}/`, { headers: { "User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9" } });
  if (!r.ok) return 0;
  const html = await r.text();
  const cards = [];
  for (const part of html.split(/class="container-fluid individual_internship/).slice(1)) {
    const id = (part.match(/internshipId="(\d+)"/i) || [])[1];
    const type = (part.match(/employment_type="(\w+)"/) || [])[1] || "job";
    const href = (part.match(/data-href='([^']+)'/) || part.match(/job-title-href"[^>]*href="([^"]+)"/) || [])[1];
    const title = decode((part.match(/job-title-href"[^>]*>([\s\S]*?)<\/a>/) || [])[1]);
    if (!id || !href || !title || type !== "job") continue;
    const after = (cls) => decode((part.match(new RegExp(cls + '"[^>]*>[\\s\\S]*?<span[^>]*>([\\s\\S]*?)<\\/span>')) || [])[1]);
    const posted = decode((part.match(/color-labels"[^>]*>([\s\S]*?)<\/div>/) || [])[1]);
    const ago = posted.match(/(\d+)\s*(day|week|month)/i);
    cards.push({ id, source: "Internshala", title, url: "https://internshala.com" + href,
                 company: decode((part.match(/company-name"[^>]*>([\s\S]*?)<\/p>/) || [])[1]) || "Unknown",
                 location: [...((part.split(/class="row-1-item\s+locations"/)[1] || "").split("</p>")[0].matchAll(/<a[^>]*>([^<]+)<\/a>/g))].map((m) => m[1].trim()).join(", "),
                 experience: after("ic-16-briefcase") || "Not specified", salary: after("ic-16-money"), posted,
                 posted_days: /today|just now|hour/i.test(posted) ? 0 : ago ? +ago[1] * { day: 1, week: 7, month: 30 }[ago[2].toLowerCase()] : null,
                 work_type: "full time", description: "" });
  }
  const ids = cards.map(uidOf);
  const known = new Set();
  if (ids.length) (await env.DB.prepare(`SELECT id FROM seen WHERE id IN (${ids.map(() => "?").join(",")})`).bind(...ids).all()).results.forEach((x) => known.add(x.id));
  // the listing isn't sorted by date: only jobs from the catch-up window
  const fresh = cards.filter((c) => !known.has(uidOf(c)) && (c.posted_days === null || c.posted_days <= CONFIG.catchup_days));
  for (const c of fresh) {
    if (titleExcluded(c.title) || b.left <= 12) continue;
    const d = await b.fetch(c.url, { headers: { "User-Agent": UA } });
    if (d.ok) {
      const h = await d.text();
      c.description = decode((h.split('class="internship_details')[1] || "").split(/class="(?:activity_section|buttons_container)/)[0].replace(/^[^>]*>/, "")).slice(0, 6000);
    }
  }
  return addJobs(env, fresh.filter((c) => c.description || titleExcluded(c.title)));
}

// Wellfound public role pages (job data in __NEXT_DATA__): two pages per step; blocked = 3 h pause.
async function srcWellfound(env, b) {
  if (now() < (await getState(env, "wf_backoff", 0))) return 0;
  const pages = CONFIG.wellfound_pages;
  let i = (await getState(env, "wf_i", 0)) % pages.length;
  const jobs = [];
  for (let n = 0; n < 2; n++, i = (i + 1) % pages.length) {
    const r = await b.fetch("https://wellfound.com" + pages[i], { headers: { "User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9" } });
    if (r.status === 403 || r.status === 429) { await setState(env, "wf_backoff", now() + 3 * 3600 * 1000); break; }
    if (!r.ok) continue;
    const m = (await r.text()).match(/<script id="__NEXT_DATA__"[^>]*>([\s\S]*?)<\/script>/);
    if (!m) continue;
    let data;
    try { const st = JSON.parse(m[1]).props.pageProps.apolloState || {}; data = st.data || st; } catch { continue; }
    const companyOf = {};
    for (const v of Object.values(data)) {
      if (v && v.__typename === "StartupResult") for (const ref of v.highlightedJobListings || []) companyOf[String(ref.__ref || "").split(":").pop()] = v.name || "Unknown";
    }
    for (const v of Object.values(data)) {
      if (!v || v.__typename !== "JobListingSearchResult" || !v.title) continue;
      const id = String(v.id || "");
      const lo = v.yearsExperienceMin, hi = v.yearsExperienceMax;
      const posted = typeof v.liveStartAt === "number" ? new Date(v.liveStartAt * 1000).toISOString() : "";
      jobs.push({ id, source: "Wellfound", title: decode(v.title), company: companyOf[id] || "Unknown",
                  location: [...new Set([...(v.locationNames || []), ...(v.remote ? ["Remote"] : [])])].join(", "),
                  experience: lo != null && hi != null ? `${lo}-${hi} years` : lo != null ? `${lo}+ years` : "Not specified",
                  posted, posted_days: daysAgo(posted), url: `https://wellfound.com/jobs/${id}-${v.slug || ""}`.replace(/-$/, ""),
                  description: decode(v.description || ""), work_type: String(v.jobType || "") });
    }
  }
  await setState(env, "wf_i", i);
  return addJobs(env, jobs.filter((j) => j.posted_days === null || j.posted_days <= CONFIG.catchup_days));
}

// ---------------------------------------------------------------- Apify (paid, capped)
//
// One manager for every paid source. The day's budget = credit left / days left in the cycle; each source
// gets a share and runs only when its turn is due. Spend is counted at the real cost of each run.
//  - Naukri hourly. Its "only new jobs" memory is saved only when a run FINISHES, so results are limited
//    (maxResults) to what the run's cap can pay: a run cut off by its cap re-bought the same ~450 jobs.
//  - LinkedIn per city every 3 h, only for what the free reading missed: skipJobId = every LinkedIn job
//    already seen in that window (never charged), excluded title words dropped before charging.
//  - Indeed every 8 h (no "skip known" option: each run re-buys the last 24 h).
const APIFY = "https://api.apify.com/v2";
const PRICE = { naukri: 0.0004, linkedin: 0.0004, indeed: 0.0001 };

const NAUKRI_EVERY_MS = 4 * 60 * 1000;  // runs start every ~4 min (Apify step every 2 min); ~$0.0015 per run, ~$0.6/day

function apifyJobsDue(st, env) {
  const due = [];
  const t = now(), last = st.last || {};
  // With the GitHub reader (GH_TOKEN) covering LinkedIn + Indeed for free, the whole Apify budget goes to Naukri,
  // every 30 min (measured Nov 5: ~200 new jobs/day x $0.0004 + $0.001 per run = ~$0.13/day of the ~$0.155 left).
  // Without it: Naukri hourly, LinkedIn per city every 3 h (only missed jobs), Indeed every 8 h.
  const reader = !!env.GH_TOKEN;
  for (const g of CONFIG.naukri.groups) {
    const key = `naukri:${g.name}`;
    const every = reader ? NAUKRI_EVERY_MS : 3600 * 1000;
    const runsPerDay = DAY / every;
    if (t - (last[key] || 0) >= every) due.push({ key, share: (reader ? 0.9 : 0.35) / runsPerDay / CONFIG.naukri.groups.length, group: g });
  }
  if (reader) return due;
  for (const place of CONFIG.linkedin_apify.places) {  // LinkedIn = the biggest source: each city every 3 h
    const key = `li:${place}`;
    if (t - (last[key] || 0) >= 3 * 3600 * 1000) due.push({ key, share: 0.45 / 8 / CONFIG.linkedin_apify.places.length, place });
  }
  if (t - (last.indeed || 0) >= 8 * 3600 * 1000) due.push({ key: "indeed", share: 0.2 / 3 });
  return due.sort((a, b) => (last[a.key] || 0) - (last[b.key] || 0));  // longest waiting first
}

// Naukri lists internships (unpaid / stipend, "3 months duration") under job-like titles with "0-2 years" and
// employmentType "Full Time, Permanent"; only jobType / the internship block tell (Nov 6: Allerin "Junior Software Developer").
const isNaukriIntern = (x) => /intern/i.test(String(x.jobType || "")) || (x.internship && typeof x.internship === "object" && Object.keys(x.internship).length > 0);
const mapNaukri = (x) => ({
  id: String(x.jobId), source: "Naukri", title: decode(x.title), company: x.companyName || "Unknown", location: x.location || "",
  experience: String(x.experienceText || "Not specified").replace("Yrs", "years").replace("Yr", "year"), posted: x.createdDate || "",
  posted_days: daysAgo(x.createdDate), url: x.portalUrl || x.staticUrl || "", description: decode(x.description || x.shortDescription || ""),
  work_type: x.employmentType || x.jobType || "",
  // companyApplyJob true = "Apply on company site", false = Naukri's own apply (checked by hand, Nov 2026)
  apply_mode: x.companyApplyJob === true ? "site" : x.companyApplyJob === false ? "easy" : null });
const mapIndeed = (x) => {
  const attrs = Array.isArray(x.attributes) ? x.attributes : [];
  const posted = x.postedAt || x.datePosted || "";
  return { id: String(x.id || x.url || x.title), source: "Indeed", title: decode(x.title), company: x.companyName || x.company || "Unknown",
           location: x.location || "", experience: attrs.filter((a) => /year/i.test(String(a))).join(", ") || "Not specified",
           posted: String(posted), posted_days: daysAgo(posted), url: x.applyUrl || x.url || "",
           description: decode(x.descriptionText || x.description || ""), work_type: Array.isArray(x.jobTypes) ? x.jobTypes.join(", ") : "" };
};
// A "Remote" search's jobs keep their office city as location; mark them (free_boards.remote_location).
const remoteLoc = (loc) => /remote/i.test(loc || "") ? loc : loc ? `Remote, ${loc}` : "Remote";
const mapLinkedIn = (x) => {
  const posted = x.postedDate || x.publishedAt || "";
  return { id: String(x.id || x.jobUrl || x.title), source: "LinkedIn", title: decode(x.title), company: x.companyName || "Unknown",
           location: x.location || "", experience: x.experienceLevel || "Not specified", posted: String(posted || x.postedTime || ""),
           posted_days: posted ? daysAgo(posted) : null, url: x.jobUrl || x.url || x.applyUrl || "",
           description: decode(x.description || ""), work_type: x.contractType || x.workType || "" };
};

async function srcApify(env, b) {
  if (!env.APIFY_TOKEN) return 0;
  const st = await getState(env, "ap", { runs: {}, last: {}, spend: {} });
  // several keys (comma-separated secret): a run in progress stays on its own key; a new run takes the first key with credit left
  const tokens = String(env.APIFY_TOKEN).split(/[,;\s]+/).filter(Boolean);
  const authOf = (t) => ({ headers: { Authorization: `Bearer ${t}` } });
  let auth = authOf((Object.values(st.runs || {})[0] || {}).token || tokens[0]);
  const today = new Date().toISOString().slice(0, 10);
  st.spend = { [today]: (st.spend || {})[today] || 0 };

  // 1) a run in progress: read its results (60 per step), then count its real cost
  const [key, run] = Object.entries(st.runs || {})[0] || [];
  if (key) {
    const info = (await (await b.fetch(`${APIFY}/actor-runs/${run.id}`, auth)).json()).data || {};
    if (["READY", "RUNNING"].includes(info.status) && now() - run.at < 20 * 60 * 1000) return 0;
    let added = 0, done = !info.defaultDatasetId;
    if (info.defaultDatasetId) {
      const items = await (await b.fetch(`${APIFY}/datasets/${info.defaultDatasetId}/items?clean=true&offset=${run.offset || 0}&limit=60`, auth)).json();
      const list = Array.isArray(items) ? items : [];
      const notTech = new RegExp(CONFIG.naukri_not_tech, "i");
      const jobs = key.startsWith("naukri") ? list.filter((x) => x.title && x.jobId && !isNaukriIntern(x) && !notTech.test(x.functionalArea || "")).map(mapNaukri)
                 : key === "indeed" ? list.filter((x) => x.title).map(mapIndeed)
                 : list.filter((x) => x.title).map(mapLinkedIn).map((j) => key === "li:Remote" ? { ...j, location: remoteLoc(j.location) } : j);
      added = await addJobs(env, jobs);
      run.offset = (run.offset || 0) + list.length;
      done = list.length < 60;
    }
    if (done) {
      const cost = Number(info.usageTotalUsd) || run.cap;
      st.spend[today] = Math.max(0, (st.spend[today] || 0) - run.cap + cost);  // the reserve becomes the real cost
      delete st.runs[key];
    }
    await setState(env, "ap", st);
    return added;
  }

  // 2) start the source that has waited longest, if today's budget allows
  let limRes, lim;
  let bestLeft = -1;
  for (const t of tokens) {
    const r = await b.fetch(`${APIFY}/users/me/limits`, authOf(t));
    const l = (await r.json().catch(() => ({}))).data;
    if (!l || !l.limits) { if (!lim) { limRes = r; } continue; }
    const lf = l.limits.maxMonthlyUsageUsd - l.current.monthlyUsageUsd;
    if (lf > bestLeft) { bestLeft = lf; lim = l; limRes = r; auth = authOf(t); st.tok = t; }
    if (lf >= 0.03) break;  // this key still has credit: use it
  }
  if (!lim || !lim.limits) throw new Error(`Apify rejected the token (HTTP ${limRes.status}): put a valid APIFY_API_KEY in .env and run python cloud/deploy.py`);
  const left = lim.limits.maxMonthlyUsageUsd - lim.current.monthlyUsageUsd;
  const daysLeft = Math.max(1, Math.ceil((Date.parse(lim.monthlyUsageCycle.endAt) - now()) / DAY));
  const daily = Math.max(0, left / daysLeft);
  await warnApifyCredit(env, b, left, lim.monthlyUsageCycle.endAt);
  for (const job of apifyJobsDue(st, env)) {
    // Each run may spend at least MIN_RUN (most cost far less: spend is counted at the real cost), never more
    // than what's left of today's budget.
    // what's left today; while the month has room a run may always spend its small minimum (a day that went
    // over must not stop Naukri / LinkedIn until tomorrow; spend is counted at the real cost, usually far less)
    const leftToday = Math.max(daily - (st.spend[today] || 0), left > 0.5 ? 0.006 : 0);
    const cap = Math.min(Math.max(0.006, daily * job.share * 1.5), leftToday);
    st.last[job.key] = now();
    if (cap < 0.003) continue;  // today's budget is used up: this source waits for its next turn
    const sinceH = Math.min(CONFIG.catchup_days * 24, (now() - ((st.prev || {})[job.key] || now() - CONFIG.posted_within_days * DAY)) / 3600000 + 1);
    let actor, input;
    if (job.key.startsWith("naukri")) {
      actor = CONFIG.naukri.actor;
      const days = Math.ceil(sinceH / 24);
      const g = job.group;
      const shift = Math.floor(now() / 1800000) % Math.max(1, g.terms.length);  // rotate: maxResults is shared, earlier terms go first
      input = { ...CONFIG.naukri.input, searchQueries: [...g.terms.slice(shift), ...g.terms.slice(0, shift)], freshness: days <= 1 ? 1 : days <= 3 ? 3 : 7, skipReposts: true,
                stateKey: CONFIG.naukri.input.stateKey + (g.name === "clean" ? "" : `-${g.name}`),
                maxResults: Math.max(20, Math.floor((cap - 0.002) / PRICE.naukri)) };
      if (g.category) input.roleCategory = g.category;
    } else if (job.key === "indeed") {
      actor = CONFIG.indeed.actor;
      input = { ...CONFIG.indeed.input, maxItems: Math.max(20, Math.floor((cap - 0.002) / PRICE.indeed)) };
    } else {
      actor = CONFIG.linkedin_apify.actor;
      const seconds = Math.round(sinceH * 3600);
      const rows = (await env.DB.prepare("SELECT id FROM seen WHERE id LIKE 'LinkedIn:%' AND at > ?").bind(now() - seconds * 1000 - DAY).all()).results;
      const loc = job.place === "Remote" ? "India" : job.place;
      input = { ...CONFIG.linkedin_apify.input, keywords: CONFIG.linkedin_apify.keywords, location: loc,
                skipJobId: rows.map((r) => r.id.slice("LinkedIn:".length)),
                urlParam: [...CONFIG.linkedin_apify.input.urlParam, { key: "f_TPR", value: `r${seconds}` },
                           ...(job.place === "Remote" ? [{ key: "f_WT", value: "2" }] : [])],
                limit: Math.max(10, Math.floor((cap - 0.002) / PRICE.linkedin)) };
    }
    const res = await b.fetch(`${APIFY}/acts/${actor.replace("/", "~")}/runs?maxTotalChargeUsd=${cap.toFixed(3)}&timeout=900`, {
      method: "POST", headers: { ...auth.headers, "Content-Type": "application/json" }, body: JSON.stringify(input) });
    const body = await res.json().catch(() => ({}));
    const data = body.data || {};
    if (!data.id) {  // never fail silently again (Nov 19: Naukri sat idle for hours with "ok, 0 added")
      await setState(env, "ap", st);
      throw new Error(`Apify did not start ${job.key} (HTTP ${res.status}): ${String(body.error?.message || body.error?.type || JSON.stringify(body)).slice(0, 200)}`);
    }
    if (data.id) {
      st.runs[job.key] = { id: data.id, cap, at: now(), offset: 0, token: st.tok };
      st.spend[today] = (st.spend[today] || 0) + cap;  // reserved until the real cost is known
      st.prev = { ...(st.prev || {}), [job.key]: now() };
    }
    break;
  }
  await setState(env, "ap", st);
  return 0;
}

// Tell the owner BEFORE Naukri / paid reads stop, and when they have stopped (Nov 19: credit ran out at 06:04 and nobody knew for 8 hours).
// One message per level per billing cycle: "low" under $0.80, "out" under $0.25 (the runs then stop on their own).
async function warnApifyCredit(env, b, left, cycleEnd) {
  const level = left < 0.25 ? "out" : left < 0.8 ? "low" : "ok";
  await setState(env, "apify_credit", { left: +left.toFixed(3), level, at: now(), resets: cycleEnd });
  if (level === "ok" || !env.TELEGRAM_CHAT_ID) return;
  const sent = await getState(env, "apify_warn", {});
  const cycle = String(cycleEnd || "").slice(0, 10);
  if (sent.cycle === cycle && (sent[level] || (level === "low" && sent.out))) return;
  const text = level === "out"
    ? `⛔ <b>Naukri has stopped</b>: the Apify credit is used up ($${left.toFixed(2)} left of $5).
No new Naukri jobs will arrive until you top up at console.apify.com/billing or the cycle resets (${cycle}). LinkedIn, Indeed, Telegram, Internshala and company pages keep running.`
    : `⚠️ <b>Apify credit is low</b>: $${left.toFixed(2)} left. Naukri will stop in a few hours unless you top up (console.apify.com/billing) or slow it down.`;
  const r = await tg(env, b, "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, text, parse_mode: "HTML", disable_web_page_preview: true });
  if (r.ok) await setState(env, "apify_warn", { ...(sent.cycle === cycle ? sent : {}), cycle, [level]: now() });
}

// ---------------------------------------------------------------- AI check (Groq, your keys)

function condense(text, limit = 2800) {  // llm_filter._condense
  text = String(text || "").replace(/[ \t]+/g, " ").trim();
  if (text.length <= limit) return text;
  const headLen = Math.floor(limit / 4), budget = limit - headLen;
  const pri = /\d+\s*\+?\s*(?:-|–|to)?\s*\d*\s*\+?\s*(?:years?|yrs)|intern|stipend|unpaid|fresher|apprentice|contract|part[\s-]?time|freelance|employment type|job type/gi;
  const key = /years?|yrs|experience|fresher|graduate|batch|intern|stipend|unpaid|duration|contract|part[\s-]?time|full[\s-]?time|freelance|employment|job type|shift|voice process|calls?|senior|level/gi;
  const wins = [];
  for (const [re, rank] of [[pri, 0], [key, 1]]) { re.lastIndex = headLen; let m; while ((m = re.exec(text))) wins.push([m.index, m.index + m[0].length, rank]); }
  wins.sort((a, b) => a[2] - b[2] || a[0] - b[0]);
  const chosen = []; let used = 0;
  for (const [s0, e0] of wins) {
    const s = Math.max(headLen, s0 - 140), e = Math.min(text.length, e0 + 140);
    if (chosen.some(([cs, ce]) => s < ce && e > cs) || used + (e - s) + 3 > budget) continue;
    chosen.push([s, e]); used += e - s + 3;
  }
  chosen.sort((a, b) => a[0] - b[0]);
  return (text.slice(0, headLen) + chosen.map(([s, e]) => " … " + text.slice(s, e)).join("")).replace(/\s*\n\s*/g, " / ");
}

function jobBlock(n, j) {
  const meta = { title: j.title, company: j.company, site: j.source, "exp field": j.experience, type: j.work_type || null };
  const m = Object.entries(meta).filter(([, v]) => v && v !== "Not disclosed" && v !== "Not specified").map(([k, v]) => `${k}: ${v}`).join("; ");
  return `#${n} ${m}\n${condense(j.description) || "(no description)"}`;
}

// Groq key+model pairs that hit their daily limit (kept while this Worker instance lives): skipping them
// saves subrequests (12 failing tries per call otherwise, of ~45 per run).
const aiSkip = new Map();
// Daily-limit / bad-key markers survive the Worker's isolate restarts (measured Nov 18: with an in-memory map only, every minute re-probed all
// exhausted Groq keys: 1,100+ failed calls a day that ate the subrequest budget, so NVIDIA (the free fallback) was reached 1-8 times a day).
let skipsLoadedAt = 0;
async function loadSkips(env) {
  if (now() - skipsLoadedAt < 120000) return;
  skipsLoadedAt = now();
  try {
    const raw = await getState(env, "ai_skips", {});
    for (const [k, until] of Object.entries(raw || {})) if (until > now() && (aiSkip.get(k) || 0) < until) aiSkip.set(k, until);
  } catch { /* the markers are an optimisation only */ }
}
async function saveSkip(env, k, until) {
  try {
    const raw = (await getState(env, "ai_skips", {})) || {};
    for (const [kk, u] of Object.entries(raw)) if (u <= now()) delete raw[kk];
    raw[k] = until;
    await setState(env, "ai_skips", raw);
  } catch { /* ignore */ }
}
// NVIDIA (build.nvidia.com, free, per-key limits): fallback after Groq. Tested on the laptop's 45 filter
// cases: nemotron-3-ultra 45/45 (thinking off), nemotron-3.5-lightning 45/45.
const NVIDIA_MODELS = ["nvidia/nemotron-3-ultra-550b-a55b", "nvidia/nemotron-3.5-lightning-30b-a3b"];

function parseItems(content, allowEmpty) {
  try {
    let text = String(content || "").trim();
    const fence = text.match(/```(?:json)?\s*([\s\S]*?)```/);
    if (fence) text = fence[1];
    const a = text.indexOf("{"), z = text.lastIndexOf("}");
    if (a !== -1 && z > a) text = text.slice(a, z + 1);
    const data = JSON.parse(text || "{}");
    const items = data.r || data.results;
    if (Array.isArray(items) && (items.length || allowEmpty)) return items;
  } catch { /* not JSON */ }
  return null;
}

// Token use per call (day = IST date, per provider/model/key number/step): read it at GET /api/usage.
async function logUsage(env, provider, model, keyNo, step, u, fail, n = 1) {
  try {
    const day = new Date(now() + 19800000).toISOString().slice(0, 10);
    await env.DB.prepare("INSERT INTO ai_usage (day, provider, model, key_no, step, calls, fails, tok_in, tok_out, tok_total, tok_cached) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(day, provider, model, key_no, step) DO UPDATE SET calls = calls + ?, fails = fails + ?, tok_in = tok_in + ?, tok_out = tok_out + ?, tok_total = tok_total + ?, tok_cached = tok_cached + ?")
      .bind(day, provider, model, keyNo, step, fail ? 0 : n, fail ? n : 0, u?.prompt_tokens || 0, u?.completion_tokens || 0, u?.total_tokens || 0, u?.prompt_tokens_details?.cached_tokens || 0,
            fail ? 0 : n, fail ? n : 0, u?.prompt_tokens || 0, u?.completion_tokens || 0, u?.total_tokens || 0, u?.prompt_tokens_details?.cached_tokens || 0).run();
  } catch { /* logging never breaks a call */ }
}

async function groq(env, b, system, user, schema, name, allowEmpty = false, effort = "low") {
  await loadSkips(env);
  const keys = String(env.GROQ_KEYS || "").split(",").map((k) => k.trim()).filter(Boolean);
  const start = Math.floor(now() / 60000) % Math.max(1, keys.length);
  const order = keys.slice(start).concat(keys.slice(0, start));
  for (const model of CONFIG.models) {
    for (const key of order) {
      const keyNo = keys.indexOf(key) + 1;
      const skipKey = key.slice(-6) + model;
      if ((aiSkip.get(skipKey) || 0) > now()) continue;
      if (b.left < 3) throw new Error("no subrequests left");
      const body = { model, temperature: 0, max_completion_tokens: 2200,  // Groq counts this reserve against the 8k tokens/min of the key: 4000 allowed ~1 call/min/key
                     messages: [{ role: "system", content: system }, { role: "user", content: user }],
                     response_format: { type: "json_schema", json_schema: { name, strict: true, schema } } };
      if (model.startsWith("openai/gpt-oss")) body.reasoning_effort = effort;
      else { body.response_format = { type: "json_object" }; body.messages[1].content += "\n\nReply with JSON matching this schema:\n" + JSON.stringify(schema); }
      const r = await b.fetch("https://api.groq.com/openai/v1/chat/completions", {
        method: "POST", headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" }, body: JSON.stringify(body) });
      if (!r.ok) {  // per-minute / daily limit or bad key: the next key, then the next model
        await logUsage(env, "groq", model, keyNo, name, null, true);
        if (r.status === 401 || r.status === 403) { aiSkip.set(skipKey, now() + 30 * 60 * 1000); await saveSkip(env, skipKey, now() + 30 * 60 * 1000); }
        else if (r.status === 429) {
          const txt = await r.text();
          if (/\(TPD\)|\(RPD\)|per day/.test(txt)) { aiSkip.set(skipKey, now() + 30 * 60 * 1000); await saveSkip(env, skipKey, now() + 30 * 60 * 1000); }
          else aiSkip.set(skipKey, now() + Math.min(60, Math.max(5, Math.ceil(Number(r.headers.get("retry-after")) || 15))) * 1000);  // per-minute limit: rest this key+model briefly instead of retrying it on every call
        }
        continue;
      }
      const resp = await r.json();
      await logUsage(env, "groq", model, keyNo, name, resp.usage, false);
      const items = parseItems(resp.choices?.[0]?.message?.content, allowEmpty);
      if (items) return items;
    }
  }
  const nkeys = String(env.NVIDIA_KEYS || "").split(",").map((k) => k.trim()).filter(Boolean);
  const nstart = Math.floor(now() / 60000) % Math.max(1, nkeys.length);
  const norder = nkeys.slice(nstart).concat(nkeys.slice(0, nstart));
  for (const model of NVIDIA_MODELS) {
    for (const key of norder) {
      const keyNo = nkeys.indexOf(key) + 1;
      const skipKey = key.slice(-6) + model;
      if ((aiSkip.get(skipKey) || 0) > now()) continue;
      if (b.left < 3) throw new Error("no subrequests left");
      const body = { model, temperature: 0, max_tokens: 4000, response_format: { type: "json_object" },
                     chat_template_kwargs: { enable_thinking: false },
                     messages: [{ role: "system", content: system },
                                { role: "user", content: user + "\n\nReply with JSON matching this schema:\n" + JSON.stringify(schema) }] };
      let r;
      try {
        r = await b.fetch("https://integrate.api.nvidia.com/v1/chat/completions", {
          method: "POST", headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
          body: JSON.stringify(body), signal: AbortSignal.timeout(60000) });
      } catch { aiSkip.set(skipKey, now() + 10 * 60 * 1000); await logUsage(env, "nvidia", model, keyNo, name, null, true); continue; }  // overloaded: skip it a while
      if (!r.ok) {
        await logUsage(env, "nvidia", model, keyNo, name, null, true);
        aiSkip.set(skipKey, now() + (r.status === 429 ? 30 * 1000 : 30 * 60 * 1000));
        continue;
      }
      const resp = await r.json();
      await logUsage(env, "nvidia", model, keyNo, name, resp.usage, false);
      const items = parseItems(resp.choices?.[0]?.message?.content, allowEmpty);
      if (items) return items;
    }
  }
  throw new Error("every AI key is busy or used up");
}

// Same post on another board / a repost: reuse the earlier AI answer instead of paying again (measured: ~23% of
// facts calls were title|company repeats). Same idea as the laptop's _same_post: only a near-identical description
// counts (reposts 0.97-0.99, other openings 0.04-0.50); decide() still runs on the NEW job (its location/board rules).
function postGrams(text) {
  const t = String(text || "").toLowerCase().replace(/\s+/g, " ").trim().slice(0, 1500);
  const w = t.split(" "), grams = new Set();
  for (let i = 0; i + 2 < w.length; i++) grams.add(w[i] + " " + w[i + 1] + " " + w[i + 2]);
  return { t, grams };
}
function samePost(a, b) {
  const x = postGrams(a), y = postGrams(b);
  if (x.t.length < 200 || y.t.length < 200) return x.t.length > 0 && x.t === y.t;  // too short to compare: only an exact copy
  let hit = 0;
  for (const g of x.grams) if (y.grams.has(g)) hit++;
  return hit / (x.grams.size + y.grams.size - hit || 1) >= 0.85;
}
async function findReusable(env, rows) {
  const reuse = new Map();
  try {
    const since = now() - 7 * DAY;
    const res = await env.DB.batch(rows.map((j) => env.DB.prepare(
      "SELECT description, facts, fit FROM jobs INDEXED BY jobs_tcf WHERE title = ? COLLATE NOCASE AND company = ? COLLATE NOCASE AND id != ? AND found_at > ? AND facts IS NOT NULL AND facts != '' AND status IN ('keep','reject') ORDER BY found_at DESC LIMIT 3")
      .bind(j.title, j.company, j.id, since)));
    rows.forEach((j, i) => {
      for (const o of res[i].results || []) {
        if (!samePost(j.description, o.description)) continue;
        try { reuse.set(j.id, { f: JSON.parse(o.facts), fit: o.fit ? JSON.parse(o.fit) : null }); } catch { /* unreadable: ask the AI */ }
        break;
      }
    });
  } catch { /* no reuse: the AI checks as before */ }
  return reuse;
}

// Jobs the owner sent to the bot: tell the owner what happened to them (rejected / duplicate), since no alert follows.
const isForward = (j) => String(j.description || "").includes("(Sent to the bot");
async function tellBot(env, b, j, text) {
  if (!isForward(j) || !env.TELEGRAM_CHAT_ID || b.left < 3) return;
  try { await tg(env, b, "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, parse_mode: "HTML", disable_web_page_preview: true,
    text: `📥 <b>${esc(j.title)}</b> (${esc(j.company)}): ${text}` }); } catch { /* best effort */ }
}

async function aiStep(env, b) {
  let rows = (await env.DB.prepare("SELECT * FROM jobs WHERE status = 'new' AND tries < 3 ORDER BY found_at DESC LIMIT 10").all()).results;
  if (!rows.length) return [];
  // 1) title screen (same as the laptop's prescreen): titles that alone show the job isn't for you
  try {
    const titles = rows.map((j, i) => `${i + 1}. ${j.title}`).join(String.fromCharCode(10));
    const screen = await groq(env, b, CONFIG.title_prompt, titles, CONFIG.title_schema, "title_screen", true);
    const drop = new Map(screen.filter((r) => r && r.drop && CONFIG.title_why[r.why] && rows[r.n - 1]).map((r) => [rows[r.n - 1].id, CONFIG.title_why[r.why]]));
    if (drop.size) {
      await env.DB.batch([...drop].map(([id, cat]) => env.DB.prepare("UPDATE jobs SET status = 'reject', category = ?, reason = 'Ruled out from the title' WHERE id = ?").bind(cat, id)));
      for (const j of rows) if (drop.has(j.id)) await tellBot(env, b, j, "🚫 rejected by the AI from the title alone.");
      rows = rows.filter((j) => !drop.has(j.id));
      if (!rows.length) return [];
    }
  } catch { /* without the screen, the full check still runs */ }
  // earlier answer for the same post? (a reused "keep" also needs its earlier fit answer, else the AI checks it)
  const reuse = await findReusable(env, rows);
  for (const [id, r] of [...reuse]) {
    const [dec] = decide(r.f, rows.find((x) => x.id === id));
    if (dec === "keep" && !r.fit) reuse.delete(id);
  }
  if (reuse.size) await logUsage(env, "local", "reused-answer", 0, "reuse", null, false, reuse.size);
  const todo = rows.filter((j) => !reuse.has(j.id));
  let facts = [];
  if (todo.length) {
    try {
      facts = await groq(env, b, CONFIG.facts_prompt, "One result per job; n = job number.\n\n" + todo.map((j, i) => jobBlock(i + 1, j)).join("\n\n"),
                         CONFIG.facts_schema, "job_facts");
    } catch (e) {
      await env.DB.batch(todo.map((j) => env.DB.prepare("UPDATE jobs SET tries = tries + 1 WHERE id = ?").bind(j.id)));
      if (!reuse.size) return [];
    }
  }
  const byN = Object.fromEntries(facts.filter((r) => r && r.n).map((r) => [r.n, r]));
  const verdicts = rows.map((j) => {
    const re = reuse.get(j.id);
    if (re) { const [decision, category] = decide(re.f, j); return { f: re.f, decision, category, reused: true }; }
    const r = byN[todo.indexOf(j) + 1];
    if (!r || !ROLE[r.role] || !EMP[r.emp]) return null;
    const f = { employment_type: EMP[r.emp], min_years_required: r.yrs, freshers_welcome: !!r.fresh, needs_postgrad: !!r.pg, seniority: SEN[r.sen] || "unclear",
                role_type: ROLE[r.role], experience_evidence: r.ev || "", reason: r.why || "" };
    const [decision, category] = decide(f, j);
    return { f, decision, category };
  });
  const passing = rows.map((j, i) => [j, verdicts[i]]).filter(([, v]) => v && v.decision === "keep");
  const fits = {};
  for (const [j, v] of passing) if (v.reused) fits[j.id] = { ...reuse.get(j.id).fit, reused: true };
  const passAI = passing.filter(([, v]) => !v.reused);
  if (passing.length) {
    if (passAI.length) try {
      const res = await groq(env, b, CONFIG.fit_prompt, "One result per job; n = job number.\n\n" + passAI.map(([j], i) => jobBlock(i + 1, j)).join("\n\n"),
                             CONFIG.fit_schema, "skill_fit");
      for (const r of res) if (r && r.n && passAI[r.n - 1]) fits[passAI[r.n - 1][0].id] = r;
    } catch { /* fit check failed: those jobs stay "new" and are tried again */ }
    // Second look for fit rejections (the audit found most wrong rejections here): the full post, deeper reasoning.
    let looks = 0;
    for (const [j] of passing) {
      const ft = fits[j.id];
      if (!ft || ft.reused || ft.code !== false || looks >= 2 || b.left < 8) continue;
      looks++;
      try {
        const res = await groq(env, b, CONFIG.fit_prompt + "\n\n" + CONFIG.second_look,
          "One result per job; n = job number.\n\n" + `#1 title: ${j.title}; company: ${j.company}\n` + condense(j.description, 5000),
          CONFIG.fit_schema, "skill_fit_recheck", false, "medium");
        const r = res.find((x) => x && x.fit);
        if (r && ["strong", "partial"].includes(r.fit) && r.code !== false) fits[j.id] = { ...r, n: ft.n, second_look: "kept" };
      } catch { /* keep the first answer */ }
    }
  }
  const stmts = [], kept = [];
  rows.forEach((j, i) => {
    const v = verdicts[i];
    if (!v) { stmts.push(env.DB.prepare("UPDATE jobs SET tries = tries + 1 WHERE id = ?").bind(j.id)); return; }
    let status = v.decision, category = v.category, reason = v.f.reason, fit = null;
    if (status === "keep") {
      const ft = fits[j.id];
      if (!ft) { stmts.push(env.DB.prepare("UPDATE jobs SET tries = tries + 1 WHERE id = ?").bind(j.id)); return; }
      fit = JSON.stringify(ft);
      if (ft.code === false) { status = "reject"; category = "non_developer"; reason = ft.why || reason; }
      // Nov 12: an unfamiliar stack is not a reason to reject a developer role (only non-developer / not-fresher are)
      else kept.push({ ...j, facts: v.f, fitv: ft });
    }
    stmts.push(env.DB.prepare("UPDATE jobs SET status = ?, category = ?, reason = ?, fit = ?, facts = ? WHERE id = ?")
      .bind(status, category, reason, fit, JSON.stringify(v.f), j.id));
  });
  if (stmts.length) await env.DB.batch(stmts);
  for (const [i, j] of rows.entries()) {
    if (!isForward(j) || !verdicts[i]) continue;
    const ft = fits[j.id];
    if (verdicts[i].decision !== "keep") await tellBot(env, b, j, `🚫 rejected by the AI: ${esc(String(verdicts[i].f.reason || verdicts[i].category || "not a match").slice(0, 150))}`);
    else if (ft && ft.code === false) await tellBot(env, b, j, `🚫 rejected by the AI: ${esc(String(ft.why || "not a match").slice(0, 150))}`);
  }
  return kept;
}

// ---------------------------------------------------------------- Telegram

// Telegram HTML mode rejects a stray "<" ("< 5 min ago", "C<3"...): escape every "<" that doesn't start a tag we use.
function safeHtml(text) {
  return String(text || "").replace(/<(?!\/?(?:b|i|u|s|em|strong|code|pre|a)(?:\s[^>]*)?>)/g, "&lt;");
}

async function tg(env, b, method, params) {
  if (params && params.parse_mode === "HTML" && typeof params.text === "string") params = { ...params, text: safeHtml(params.text) };
  const r = await b.fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(params) });
  return r.json();
}

// Where you apply: "easy" = inside the board's own app (LinkedIn Easy Apply, Indeed Apply, Internshala,
// Wellfound: fine on mobile), "site" = the company's careers site (better on a laptop). Read from the job page
// for LinkedIn / Indeed; fixed per source otherwise. "" = unknown.
const MODE_BY_SOURCE = { Internshala: "easy", Wellfound: "easy", Careers: "site", Telegram: "site" };
function applyMode(j) { return j.apply_mode || MODE_BY_SOURCE[j.source] || ""; }
const MODE_LABEL = { easy: "📱 Easy Apply", site: "💻 Company site" };

// Telegram alerts are for FRESH jobs only. The AI/stored list may keep jobs up to posted_within_days (3), but an alert
// for a 2-3 day old post is a wasted tap (the opening may be closed). Age = real posting time when the source gives one,
// else (read time + "posted within N min"), else the posting date (date-only: LinkedIn/Indeed "yesterday" = < 48 h).
const ALERT_MAX_HOURS = 30;
function alertTooOld(j) {
  const p = String(j.posted || "");
  let hours = null;
  if (p.includes("T") && !p.includes("T00:00:00") && !isNaN(Date.parse(p))) hours = (Date.now() - Date.parse(p)) / 3600000;
  else if (j.within_min != null && j.found_at) hours = ((Date.now() - j.found_at) / 60000 + Number(j.within_min)) / 60;
  if (hours != null) return hours > ALERT_MAX_HOURS;
  return j.posted_days != null && +j.posted_days >= 2;
}

// Target companies (CONFIG.li_companies: IBM, NTT DATA, Cognizant... simple apply -> assessment -> interview hiring): their alerts get a
// priority banner. Names are compared without generic words (Technologies, Services, India, Limited...), whole words from the start.
const GENERIC = new RegExp("\\b(technologies|technology|services|service|limited|ltd|pvt|private|india|inc|systems|software|solutions|global|group|corporation|corp|llc)\\b", "g");
const coKey = (n) => String(n || "").toLowerCase().replace(/&/g, "").replace(GENERIC, " ").replace(/[^a-z0-9 ]/g, " ").replace(/\s+/g, " ").trim();
const TARGETS = (CONFIG.li_companies || []).map((c) => coKey(c[0])).filter((k) => k.length >= 2);
function targetCompany(company) {
  const k = coKey(company);
  if (!k) return "";
  const hit = TARGETS.find((t) => k === t || k.startsWith(t + " "));
  return hit ? hit.toUpperCase() : "";
}

async function ensureApplied(env) {  // every job marked applied (any way), one row per job: /dashboard counts these
  await env.DB.prepare("CREATE TABLE IF NOT EXISTS applied (uid TEXT PRIMARY KEY, at INTEGER NOT NULL, title TEXT, company TEXT)").run();
  await env.DB.prepare("CREATE INDEX IF NOT EXISTS applied_at ON applied(at)").run();
  if (!(await getState(env, "applied_backfill", null))) {  // earlier Telegram ✅ taps
    await env.DB.prepare("INSERT OR IGNORE INTO applied (uid, at, title, company) SELECT x.uid, MIN(x.at), j.title, j.company FROM actions x LEFT JOIN jobs j ON j.id = x.uid WHERE x.action = 'a' GROUP BY x.uid").run();
    await setState(env, "applied_backfill", true);
  }
}

const REPO_URL = "https://github.com/Rugvedrc/fresherpilot";
const STRANGER_TEXT =
  "👋 <b>Hello, and thanks for reaching out.</b>\n\n" +
  "This is <b>FresherPilot</b>, a personal job-search assistant. It reads job boards around the clock, checks each posting with AI, and sends only the relevant fresher roles to its owner.\n\n" +
  "🔒 <b>This bot is not linked to your account yet</b>, so commands such as /status, /jobs and /dashboard have nothing to show you. Each person runs their own copy, so your jobs and settings stay private.\n\n" +
  "<b>To set up your own FresherPilot</b>\n" +
  `1. Clone the project: <code>git clone ${REPO_URL}.git</code>\n` +
  "2. Follow the setup guide (README) and fill in your profile, preferred cities and API keys.\n" +
  "3. Create your own Telegram bot with @BotFather and link it to your chat.\n" +
  "4. Run <code>python main.py</code> and open http://localhost:8000.\n\n" +
  "📚 <b>Links</b>\n" +
  `• Project: ${REPO_URL}\n` +
  `• Setup guide: ${REPO_URL}#readme\n` +
  `• Deployment guide: ${REPO_URL}/blob/main/docs/DEPLOY.md\n` +
  `• Architecture: ${REPO_URL}/blob/main/docs/ARCHITECTURE.md\n\n` +
  "Questions? Contact the person who shared this bot with you. Good luck with your job search! 🚀";

function jobText(j) {  // same look as the laptop app's alerts
  const f = j.facts || {}, ft = j.fitv || {};
  const years = f.min_years_required;
  const exp = f.freshers_welcome ? "Freshers welcome" : typeof years === "number" && years ? `${years}+ yr` : years === 0 ? "0 yrs" : (j.experience || "");
  const d = j.posted_days;
  let posted = d === 0 ? "today" : d === 1 ? "1 day ago" : d != null ? `${d} days ago` : "";
  const p = String(j.posted || "");
  const ago = (m) => m < 2 ? "just now" : m < 60 ? `${Math.round(m)} min ago` : m < 2160 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} days ago`;
  if (p.includes("T") && !p.includes("T00:00:00") && !isNaN(Date.parse(p))) {  // a real time, not just a date
    posted = ago(Math.max(0, (Date.now() - Date.parse(p)) / 60000));
  } else if (j.within_min && j.found_at) {
    // LinkedIn / Indeed give only a date (UTC: "yesterday" until 05:30 IST), but the read only returned jobs
    // posted in the last within_min minutes: at most this old (Nov 5: "1 day ago" alerts were 0-20 min old)
    const m = (Date.now() - j.found_at) / 60000 + j.within_min;
    if (m < 36 * 60) posted = "< " + ago(m).replace(" ago", "") + " ago";
  }
  const tc = targetCompany(j.company);
  // Layout: header (priority banner or "New job"), the role, then one fact per line, then why it fits.
  const lines = [tc ? `⭐ <b>PRIORITY · ${esc(tc)}</b>\n<i>Simple test + interview hiring: apply fast</i>` : `🆕 <b>New job</b>`, "",
                 `💼 <b>${esc(j.title)}</b>`, `🏢 ${esc(j.company)}`];
  if (j.location) lines.push(`📍 ${esc(j.location)}`);
  if (exp) lines.push(`🎓 ${esc(exp)}`);
  if (posted) lines.push(`🕒 Posted ${posted}`);
  const mode = MODE_LABEL[applyMode(j)];
  lines.push(`🔗 ${esc(j.source)}${mode ? ` · ${mode}` : ""}`);
  if (typeof years === "number" && years >= 1 && f.freshers_welcome) lines.push("", `🎯 Lists ${years}+ yrs, but freshers are welcome: worth a try`);
  if (ft.why || f.reason) lines.push("", `💡 ${esc(ft.why || f.reason).slice(0, 260)}`);
  return lines.join("\n");
}

// Links we hand out carry the job id (read back by the extension, which follows the tab through redirects).
function fpTag(url, uid) {
  try {
    const u = new URL(url);
    if (!/^https?:$/.test(u.protocol) || u.searchParams.has("fp_job") || !uid) return url;
    u.searchParams.set("utm_source", "fresherpilot"); u.searchParams.set("utm_medium", "alert"); u.searchParams.set("fp_job", uid);
    return u.toString();
  } catch { return url; }
}

// Telegram limits callback_data to 64 BYTES: cut by bytes; a tap with a cut id is resolved by prefix (resolveUid)
function cb(action, uid) {
  let s = `${action}|${uid}`;
  const enc = new TextEncoder();
  while (enc.encode(s).length > 64) s = s.slice(0, -1);
  return s;
}
async function resolveUid(env, uid) {
  if (uid.length < 50) return uid;
  const a = await env.DB.prepare("SELECT uid FROM alerts WHERE substr(uid, 1, ?) = ? LIMIT 1").bind(uid.length, uid).first();
  return a?.uid || uid;
}

function buttons(uid, url, blogUrl, source, done) {
  const rows = [];
  if (/^https?:/.test(url || "")) {
    const row = [{ text: source === "Telegram" ? "Apply ↗" : `Open on ${source || "site"} ↗`, url: fpTag(url, uid) }];
    if (/^https?:/.test(blogUrl || "") && blogUrl !== url) row.push({ text: "Post details ↗", url: blogUrl });
    rows.push(row);
  }
  rows.push(done ? [{ text: done, callback_data: "noop|" }] : [
    { text: "✅ Applied", callback_data: cb("a", uid) }, { text: "👀 Seen", callback_data: cb("v", uid) },
    { text: "🚫 Not for me", callback_data: cb("x", uid) }]);
  return rows;
}

// One alert per real job: claim its loose keys first (laptop + Worker share this table).
// A job counts as "already shown" for 30 days: a repost within a month is skipped, one after that is
// usually a new opening and is alerted again.
const SHOWN_FOR = 2 * DAY;  // was 30 days: repeats of a role were hidden from Telegram but still listed in the app (Nov 19)
async function claim(env, keys) {
  if (!keys.length) return true;
  const t = now();
  const held = await env.DB.prepare(`SELECT k FROM claims WHERE k IN (${keys.map(() => "?").join(",")}) AND at > ?`).bind(...keys, t - SHOWN_FOR).first();
  if (held) return false;
  await env.DB.batch(keys.map((k) => env.DB.prepare("INSERT INTO claims (k, at) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET at = excluded.at").bind(k, t)));
  return true;
}

async function alreadyApplied(env, uid, title, company) {
  try {
    await ensureApplied(env);
    const row = await env.DB.prepare("SELECT 1 AS x FROM applied WHERE uid <> ? AND at > ? AND lower(trim(company)) = ? AND lower(trim(title)) = ? LIMIT 1")
      .bind(uid, now() - 45 * DAY, String(company).trim().toLowerCase(), String(title).trim().toLowerCase()).first();
    return !!row;
  } catch { return false; }
}

async function sendAlert(env, b, { uid, text, url, blog_url, source, keys, company, title, apply_mode }) {
  const prior = await env.DB.prepare("SELECT uid FROM alerts WHERE uid = ?").bind(uid).first();
  if (prior) return false;
  if ((await getState(env, "alerts_off", false)) || !env.TELEGRAM_CHAT_ID) return false;  // paused: keep the job claimable for later
  // A role the owner already APPLIED to (any board, any time): reposts and other boards' copies come with new ids, and the 2-day claim has
  // long expired (Nov 20: HCLTech "Technical Specialist" was alerted ~20 times 6 days after the application; the board then says "already applied").
  if (title && company && await alreadyApplied(env, uid, title, company)) {
    await env.DB.prepare("INSERT OR IGNORE INTO alerts (uid, text, url, blog_url, source, state, at) VALUES (?, ?, ?, ?, ?, 'dup', ?)")
      .bind(uid, text, url || "", blog_url || "", source || "", now()).run();
    return false;
  }
  if (!(await claim(env, keys || []))) {  // the same job (repost / other board) was already alerted or seen
    await env.DB.prepare("INSERT OR IGNORE INTO alerts (uid, text, url, blog_url, source, state, at) VALUES (?, ?, ?, ?, ?, 'dup', ?)")
      .bind(uid, text, url || "", blog_url || "", source || "", now()).run();
    return false;
  }
  const r = await tg(env, b, "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, text, parse_mode: "HTML", disable_web_page_preview: true,
                                               reply_markup: { inline_keyboard: buttons(uid, url, blog_url, source) } });
  if (!r.ok) {  // Telegram refused: give the claim back so the next tick retries this job instead of losing it
    if ((keys || []).length) await env.DB.batch(keys.map((k) => env.DB.prepare("DELETE FROM claims WHERE k = ?").bind(k)));
    return false;
  }
  await env.DB.prepare("INSERT OR IGNORE INTO alerts (uid, text, url, blog_url, source, at, message_id) VALUES (?, ?, ?, ?, ?, ?, ?)")
    .bind(uid, text, url || "", blog_url || "", source || "", now(), r.result?.message_id || null).run();
  return true;
}

// Anything the owner sends the bot (a forwarded post of ANY channel, a digest, a pasted job, a link alone, or plain typing) is read
// by the AI into separate jobs, then enters the normal pipeline (rules -> AI check -> alert) like every other source.
const MSG_SCHEMA = { type: "object", additionalProperties: false, required: ["r"], properties: { r: { type: "array", items: {
  type: "object", additionalProperties: false, required: ["title", "company", "location", "experience", "apply_url", "details"],
  properties: { title: { type: "string" }, company: { type: "string" }, location: { type: "string" }, experience: { type: "string" },
                apply_url: { type: "string" }, details: { type: "string" } } } } } };
const MSG_PROMPT = `You read ONE message that a job seeker forwarded or typed. It can be in any format: a single job post, a digest of many jobs, a casual note ("X is hiring freshers, link ..."), a pasted job description, a bare link with a little text, or no job at all.
Return r = one item per DISTINCT job opening in the message (max 15). Return an empty list when the message holds no job opening (greetings, ads, courses, channel promotions, questions).
For each job: title = the role as written (if only a company and general hiring is stated, use the best short description such as "Software Engineer (freshers)"); company; location (as written, "" if none); experience (as written, e.g. "0-1 years", "Freshers", else "Not specified"); apply_url = copy EXACTLY one URL from the Links list that belongs to this job, "" if none fits (never invent a URL); details = the job's requirements, skills, eligibility and responsibilities copied or condensed from the message (<= 500 characters, no marketing text).
Do not merge different roles or different companies into one item. Do not make up facts that are not in the message.`;

const fnv = (s) => { let h = 2166136261; for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619) >>> 0; } return h.toString(36); };

async function pageText(b, url) {
  try {
    const r = await b.fetch(url, { headers: { "User-Agent": UA } });
    if (!r.ok) return "";
    const html = await r.text();
    return decode(html.replace(/<(script|style|nav|footer|header|aside|svg)[\s\S]*?<\/\1>/gi, " ").replace(/<[^>]+>/g, " ")).replace(/\s+/g, " ").trim().slice(0, 5000);
  } catch { return ""; }
}

// Rule-based reading, used only when no AI key answers: numbered digests are split, each block parsed by the channel parser.
function readByRules(raw, links) {
  const starts = [...raw.matchAll(/^[ \t]*\d{1,3}[.)][ \t]+\S/gm)].map((x) => x.index);
  const ranges = starts.length >= 2 ? starts.map((a, i) => [a, i + 1 < starts.length ? starts[i + 1] : raw.length]) : [[0, raw.length]];
  const out = [];
  for (const [a, z] of ranges.slice(0, 25)) {
    const part = raw.slice(a, z);
    const ls = links.filter((l) => l.at >= a && l.at < z).map((l) => l.url);
    const f = parsePost(part.normalize("NFKC").trim().replace(/^\d{1,3}[.)]\s+/, ""), [...new Set(ls)]);
    if (f) out.push({ title: f.title, company: f.company, location: f.location, experience: f.experience, apply_url: f.url, details: part.slice(0, 500) });
  }
  return out;
}

async function ingestForward(env, b, m, say) {
  const raw = String(m.text || m.caption || "").trim();
  if (!raw) return say("⚠️ I can only read text. Send the job as text, or a photo with the details in the caption.");
  const ents = (m.entities || m.caption_entities || []).filter((e) => e.type === "text_link" || e.type === "url");
  const links = ents.map((e) => ({ url: e.type === "text_link" ? e.url : raw.slice(e.offset, e.offset + e.length), at: e.offset,
                                   label: e.type === "text_link" ? raw.slice(e.offset, e.offset + e.length).slice(0, 40) : "" }));
  for (const x of raw.matchAll(/https?:\/\/[^\s<>"]+/g)) if (!links.some((l) => Math.abs(l.at - x.index) < 3)) links.push({ url: x[0], at: x.index, label: "" });
  for (const l of links) l.url = l.url.replace(/[)\].,;!]+$/, "");
  const o = m.forward_origin || {};
  const when = new Date((o.date || m.forward_date || m.date) * 1000).toISOString();
  const chat = o.chat || m.forward_from_chat || {};
  const msgId = o.message_id || m.forward_from_message_id;
  const origin = chat.username && msgId ? `https://t.me/${chat.username}/${msgId}` : "";

  // a bare link (little other text): read the page behind it
  const stripped = raw.replace(/https?:\/\/\S+/g, "").replace(/\s+/g, " ").trim();
  let sources = [{ text: raw, links, base: 0 }];
  if (links.length && stripped.length < 40) {
    sources = [];
    for (const l of links.slice(0, 2)) { const t = await pageText(b, l.url); if (t) sources.push({ text: `${stripped}\n(Page at ${l.url})\n${t}`, links: [{ ...l, at: 0 }], base: 0 }); }
    if (!sources.length) sources = [{ text: raw, links, base: 0 }];
  }

  // AI extraction, in chunks of ~4500 characters (a digest can be long)
  let items = [], aiOk = true, cut = false;
  try {
    for (const src of sources) {
      const paras = [...src.text.matchAll(/[^\n]+(?:\n(?!\s*\n)[^\n]*)*/g)];
      const chunks = []; let cur = null;
      for (const p of paras) {
        if (cur && p.index + p[0].length - cur.a <= 4500) cur.z = p.index + p[0].length;
        else { cur = { a: p.index, z: p.index + p[0].length }; chunks.push(cur); }
      }
      if (chunks.length > 6) cut = true;
      for (const c of chunks.slice(0, 6)) {
        const text = src.text.slice(c.a, c.z);
        const ls = src.links.filter((l) => l.at >= c.a && l.at < c.z).slice(0, 25);
        const user = `Message:\n${text}\n\nLinks:\n${ls.length ? ls.map((l, i) => `${i + 1}. ${l.url}${l.label ? ` (shown as "${l.label}")` : ""}`).join("\n") : "(none)"}`;
        const res = await groq(env, b, MSG_PROMPT, user, MSG_SCHEMA, "forward_extract", true, "low");
        for (const x of res) items.push({ ...x, _links: ls.map((l) => l.url), _text: text });
      }
    }
  } catch { aiOk = false; }
  if (!aiOk) items = readByRules(raw, links).map((x) => ({ ...x, _links: links.map((l) => l.url), _text: raw }));
  if (!items.length) return say(aiOk ? "ℹ️ I didn't find a job opening in that message." : "⚠️ The AI is busy and the message didn't match a known format. Try again in a minute.");

  const jobs = [];
  if (items.length > 30) cut = true;
  for (const x of items.slice(0, 30)) {
    const title = String(x.title || "").trim().slice(0, 120);
    if (!title) continue;
    let url = String(x.apply_url || "").trim();
    if (url && !x._links.includes(url)) url = "";                     // the AI may only choose a link that was in the message
    if (!url && items.length === 1 && x._links.length === 1) url = x._links[0];
    url = url ? await unshorten(b, url) : "";
    let blogUrl = "", extra = "";
    if (url && isBlog(url)) {
      const blog = await resolveBlog(b, url);
      if (blog) { const official = await unshorten(b, blog.url || url); blogUrl = url; url = official; extra = blog.description || ""; }
    }
    const company = String(x.company || "").trim().slice(0, 80) || "Unknown";
    const single = items.length === 1 && raw.length <= 6000;
    const head = `Role: ${title}\nCompany: ${company}\nLocation: ${x.location || ""}\nExperience: ${x.experience || "Not specified"}`;
    jobs.push({ id: fnv(`${company}|${title}|${url}`.toLowerCase()).replace(/^/, "tgfwd:"), source: "Telegram", title, company, location: String(x.location || "").slice(0, 120),
      experience: String(x.experience || "Not specified").slice(0, 80), url, blog_url: blogUrl, posted: when, posted_days: daysAgo(when),
      description: `${head}\n\n${single ? raw.normalize("NFKC") : x.details}${extra ? `\n\nJob details:\n${extra}` : ""}\n\n(Sent to the bot${origin ? `, original post: ${origin}` : ""})` });
  }
  if (!jobs.length) return say("ℹ️ I didn't find a job opening in that message.");
  const ids = jobs.map(uidOf);
  const mark = ids.map(() => "?").join(",");
  const before = new Set((await env.DB.prepare(`SELECT id FROM seen WHERE id IN (${mark})`).bind(...ids).all()).results.map((r) => r.id));
  await addJobs(env, jobs);
  const st = new Map((await env.DB.prepare(`SELECT id, status, reason FROM jobs WHERE id IN (${mark})`).bind(...ids).all()).results.map((r) => [r.id, r]));
  let queued = 0, ruled = 0, known = 0;
  const lines = jobs.map((j) => {
    const r = st.get(uidOf(j)), nm = `${esc(j.title)} (${esc(j.company)})`;
    if (before.has(uidOf(j))) { known++; return `• ${nm}: already known${r ? " - " + esc(r.status) : ""}`; }
    if (r && r.status === "reject") { ruled++; return `• ${nm}: dropped by rules - ${esc(String(r.reason || "").replace(/^Rule: /, "").slice(0, 60))}`; }
    queued++; return `• ${nm}: to the AI check${j.url ? "" : " (no apply link found)"}`;
  });
  return say(`📥 <b>${jobs.length} job(s) read</b>: ${queued} to the AI check, ${ruled} dropped by rules, ${known} already known\n${lines.join("\n").slice(0, 3200)}\nJobs that pass arrive as alerts.${cut ? "\n⚠️ The message was very long: only the first part was read. Send the rest as another message." : ""}${aiOk ? "" : "\n(AI was busy: read by the basic parser.)"}`);
}

async function onTelegram(env, update) {
  const b = new Budget(40);
  if (update.update_id) {  // Telegram retries a webhook that answered slowly: never handle the same update twice
    const last = await getState(env, "tg_last_update", 0);
    if (update.update_id <= last) return;
    await setState(env, "tg_last_update", update.update_id);
  }
  const q = update.callback_query;
  if (q) {
    if (String(q.message?.chat?.id) !== String(env.TELEGRAM_CHAT_ID)) {
      await tg(env, b, "answerCallbackQuery", { callback_query_id: q.id, text: "This bot isn't linked to your account yet. Send /start for setup steps.", show_alert: true });
      return;
    }
    const [action, rawUid] = String(q.data || "").split(/\|(.*)/s);
    const uid = rawUid ? await resolveUid(env, rawUid) : rawUid;
    const label = { a: "Marked as applied ✅", v: "Marked as seen 👀", x: "Hidden from new jobs 🚫" }[action];
    if (!label || !uid) { await tg(env, b, "answerCallbackQuery", { callback_query_id: q.id }); return; }
    if (action === "a") {
      await ensureApplied(env);
      const jr = await env.DB.prepare("SELECT title, company FROM jobs WHERE id = ?").bind(uid).first();
      await env.DB.prepare("INSERT OR IGNORE INTO applied (uid, at, title, company) VALUES (?, ?, ?, ?)").bind(uid, now(), jr?.title || "", jr?.company || "").run();
    }
    await env.DB.batch([
      env.DB.prepare("INSERT INTO actions (uid, action, at) VALUES (?, ?, ?)").bind(uid, action, now()),
      env.DB.prepare("UPDATE alerts SET state = ? WHERE uid = ? AND (? = 'a' OR state IS NULL OR state NOT IN ('applied'))").bind({ a: "applied", v: "seen", x: "hidden" }[action], uid, action),
    ]);
    await tg(env, b, "answerCallbackQuery", { callback_query_id: q.id, text: label });
    const al = await env.DB.prepare("SELECT * FROM alerts WHERE uid = ?").bind(uid).first();
    await tg(env, b, "editMessageReplyMarkup", { chat_id: q.message.chat.id, message_id: q.message.message_id,
      reply_markup: { inline_keyboard: buttons(uid, al?.url, al?.blog_url, al?.source, al?.state === "applied" ? "Marked as applied ✅" : label) } });
    return;
  }
  const m = update.message;
  if (!m) return;
  if (String(m.chat?.id) !== String(env.TELEGRAM_CHAT_ID)) {  // someone else: never touch the owner's data, just explain (once per hour per chat)
    if (m.chat?.type !== "private") return;
    const k = "stranger_" + m.chat.id, last = await getState(env, k, 0);
    if (now() - last < 3600e3) return;
    await setState(env, k, now());
    await tg(env, b, "sendMessage", { chat_id: m.chat.id, parse_mode: "HTML", disable_web_page_preview: true, text: STRANGER_TEXT });
    return;
  }
  const text = String(m.text || "").trim();
  const say = (t) => tg(env, b, "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, text: t, parse_mode: "HTML" });
  const replyTo = m.reply_to_message?.message_id;   // /claude, and a reply to a message Claude sent / the "System active" message
  if (/^\/claude(@\w+)?(\s|$)/i.test(text) || (replyTo && (await getState(env, "claude_msgs", [])).includes(replyTo))) return claudeTelegram(env, b, m, text || String(m.caption || ""), say);
  if (await applyTelegram(env, b, m, say, APPLY_H, READER_REPO)) return;  // verification code / link for a waiting portal, /apply, /applystatus
  if (!text.startsWith("/")) return ingestForward(env, b, m, say);  // any non-command message = jobs to read
  if (text.startsWith("/priority")) {
    // ⭐ priority jobs (target companies) only, that you have NOT marked (Applied / Seen / Not for me) and not applied to by any route
    // (auto-apply, the app, a Telegram tap: the `applied` table). Newest first, up to 10.
    await ensureApplied(env);
    const rows = (await env.DB.prepare(`SELECT a.* FROM alerts a WHERE a.state IS NULL AND a.text LIKE '%PRIORITY%'
      AND NOT EXISTS (SELECT 1 FROM applied p WHERE p.uid = a.uid) AND NOT EXISTS (SELECT 1 FROM actions x WHERE x.uid = a.uid)
      ORDER BY a.at DESC LIMIT 10`).all()).results;
    if (!rows.length) return say("⭐ No open priority jobs: every priority job sent so far is applied, seen or marked not for you.");
    await say(`⭐ <b>${rows.length} priority job(s) you haven't seen or applied to</b> (newest first):`);
    let sent = 0, why = "";
    for (const r of rows) {
      const res = await tg(env, b, "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, text: r.text, parse_mode: "HTML",
        disable_web_page_preview: true, reply_markup: { inline_keyboard: buttons(r.uid, r.url, r.blog_url, r.source) } });
      if (res.ok) sent++; else why = String(res.description || "").slice(0, 120);
    }
    if (sent < rows.length) await say(`⚠️ ${rows.length - sent} of ${rows.length} jobs could not be shown: ${esc(why)}`);
  } else if (text.startsWith("/jobs") || text.startsWith("/easy") || text.startsWith("/site")) {
    // /easy = Easy Apply jobs (do them on the phone), /site = company-site jobs (do them on the laptop)
    const want = text.startsWith("/easy") ? "easy" : text.startsWith("/site") ? "site" : null;
    const all = (await env.DB.prepare(`SELECT a.*, j.apply_mode, j.source AS jsource FROM alerts a LEFT JOIN jobs j ON j.id = a.uid
      WHERE a.state IS NULL AND a.text != '' ORDER BY a.at DESC LIMIT 60`).all()).results;
    const rows = all.filter((r) => !want || applyMode({ apply_mode: r.apply_mode, source: r.jsource || r.source }) === want).slice(0, 5);
    if (!rows.length) return say("Nothing new right now. 🎉 New jobs come here as soon as they pass the AI check.");
    await say(`📋 <b>Newest job(s) you haven't marked:</b>`);
    let sent = 0, why = "";
    for (const r of rows) {
      const res = await tg(env, b, "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, text: r.text, parse_mode: "HTML",
        disable_web_page_preview: true, reply_markup: { inline_keyboard: buttons(r.uid, r.url, r.blog_url, r.source) } });
      if (res.ok) sent++; else why = String(res.description || "").slice(0, 120);
    }
    if (sent < rows.length) await say(`⚠️ ${rows.length - sent} of ${rows.length} jobs could not be shown: ${esc(why)}`);
  } else if (text.startsWith("/dashboard") || text.startsWith("/today")) {  // what you did today (IST day)
    const IST = 5.5 * 3600e3, t0 = Math.floor((now() + IST) / DAY) * DAY - IST;
    const one = async (sql, ...a) => (await env.DB.prepare(sql).bind(...a).first())?.n || 0;
    await ensureApplied(env);
    // applied = every job marked applied anywhere (Telegram button, auto-apply, the app's list), with its real time; priority = target company
    const rows = (await env.DB.prepare("SELECT uid, at, title, company FROM applied WHERE at >= ? ORDER BY at DESC").bind(t0 - 6 * DAY).all()).results;
    const isPri = (r) => !!targetCompany(r.company);
    const today = rows.filter((r) => r.at >= t0), pri = (l) => l.filter(isPri).length;
    const [sent, sentPri, seen, open] = await Promise.all([
      one("SELECT COUNT(*) n FROM alerts WHERE at >= ? AND COALESCE(state,'') != 'dup'", t0),
      one("SELECT COUNT(*) n FROM alerts WHERE at >= ? AND COALESCE(state,'') != 'dup' AND text LIKE '%PRIORITY%'", t0),
      one("SELECT COUNT(DISTINCT uid) n FROM actions WHERE action = 'v' AND at >= ?", t0),
      one("SELECT COUNT(*) n FROM alerts WHERE state IS NULL AND at >= ?", now() - DAY),
    ]);
    const applied = today.length, appliedPri = pri(today), wk = rows.length, wkPri = pri(rows);
    const list = [...today.filter(isPri), ...today.filter((r) => !isPri(r))].slice(0, 12).map((r) => ({ ...r, pri: isPri(r) }));
    const bar = (n, of) => { const k = of ? Math.round((10 * n) / of) : 0; return "▰".repeat(k) + "▱".repeat(10 - k); };
    const date = new Date(now() + IST).toISOString().slice(0, 10);
    await say(`📊 <b>Dashboard · ${date}</b>\n\n` +
      `✅ <b>Applied today: ${applied}</b>\n` +
      `⭐ <b>Priority applied: ${appliedPri}</b> of ${sentPri} priority alerts sent\n` +
      `${bar(applied, sent)} ${applied} applied · ${sent} alerts today\n\n` +
      `🔔 Alerts sent today: ${sent}\n👀 Marked seen: ${seen}\n📥 Still unmarked (24 h): ${open}\n\n` +
      `📅 <b>Last 7 days</b>: ${wk} applied · ${wkPri} priority` +
      (list.length ? `\n\n<b>Applied today</b>\n${list.map((r) => `${r.pri ? "⭐" : "•"} ${esc(r.title || "Job")}${r.company ? ` · ${esc(r.company)}` : ""}`).join("\n")}` : "\n\nNothing applied yet today. Send /jobs to see what is waiting."));
  } else if (text.startsWith("/stop")) { await setState(env, "alerts_off", true); await say("🔕 Alerts paused. Send /resume to turn them back on."); }
  else if (text.startsWith("/resume") || text.startsWith("/start")) { await setState(env, "alerts_off", false); await say("🔔 Alerts are on."); }
  else if (text.startsWith("/status")) {  // where every job is right now (same as the dashboard's Pipeline tab)
    const p = await pipelineStatus(env);
    const ago = (m) => (m === null || m === undefined ? "never" : m < 1 ? "<1 min ago" : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.floor(m / 60)} h ${m % 60} min ago` : `${Math.round(m / 1440)} days ago`);
    const clock = (ms) => (ms ? new Date(ms + 5.5 * 3600e3).toISOString().slice(11, 16) : "--:--");  // IST hh:mm
    const lines = p.sources.map((x) => `${x.status === "ok" ? "✅" : "⚠️"} <b>${x.name}</b>: checked ${ago(x.last_read_min)} (${clock(x.last_read_at)} IST, every ~${x.every_min} min)
` +
      `    newest new job: ${ago(x.last_new_min)} · ${x.found_1h} new in 1 h, ${x.found_24h} in 24 h, ${x.approved_24h} approved` +
      (x.note ? `
    ${esc(x.note)}` : ""));
    const st = p.stages;
    // real 24 h outcome per job (not a timer): why jobs were not alerted
    const why = (await env.DB.prepare(`SELECT CASE WHEN status='keep' THEN 'approved' ELSE COALESCE(category,'other') END AS c, COUNT(*) AS n
      FROM jobs WHERE found_at > ? GROUP BY c ORDER BY n DESC LIMIT 8`).bind(now() - 24 * 3600e3).all()).results;
    const total24 = p.sources.reduce((a, x) => a + x.found_24h, 0);
    const whyTxt = why.map((r) => `${String(r.c).replace(/_/g, " ")} ${r.n}`).join(" · ");
    await say(`📊 <b>Pipeline now</b> (${clock(p.now)} IST)\nA "checked" time only means the source was polled; the real results are below.\n${lines.join("\n")}\n\n` +
      `<b>Last 24 h</b>: ${total24} jobs found → ${whyTxt}\n\n` +
      `<b>Last hour</b>: ${st.found_1h} new jobs → ${st.rule_rejected_1h} ruled out by rules (city / experience / title) → ` +
      `${st.ai_rejected_1h} rejected by the AI → ${st.approved_1h} approved → ${st.alerts_1h} alerts sent.\n` +
      `${st.waiting_ai ? "⏳" : "✅"} Waiting for the AI check: ${st.waiting_ai}` +
      (st.oldest_waiting_min !== null ? ` (oldest ${ago(st.oldest_waiting_min)})` : "") +
      (st.stuck_ai ? ` · ⚠️ ${st.stuck_ai} failed 3 times` : "") + "\n" +
      `🔔 Alerts: ${st.alerts_24h} in 24 h, last ${ago(st.last_alert_min)}${p.alerts_paused ? " · ⚠️ PAUSED (send /resume)" : ""}
` +
      `💾 Cloud database today: ${Math.round(p.d1.r / 50000)}% of free reads, ${Math.round(p.d1.w / 1000)}% of free writes`);
  } else if (text.startsWith("/laptopoff") || text.startsWith("/cloud")) {
    // Hand everything to the cloud now: forget any laptop heartbeat (an always-on laptop pauses the cloud's
    // readers for 15 min) and start the GitHub reader (LinkedIn + Indeed) at once instead of within 10 min.
    await setState(env, "laptop_seen", 0);
    await setState(env, "gh_dispatch", 0);
    let reader = "GitHub reader (LinkedIn + Indeed): not set up";
    if (env.GH_TOKEN && READER_REPO) {
      try { await dispatchReader(env, b); reader = "GitHub reader (LinkedIn + Indeed): started"; }
      catch (e) { reader = `GitHub reader: couldn't start (${esc(String(e).slice(0, 80))})`; }
    }
    await say("☁️ <b>The cloud is in charge.</b> Your laptop can be off.\n" +
              "• Telegram, Naukri, Internshala, Wellfound and career pages: read from the next minute\n" +
              `• ${reader}\n• AI check and alerts: every minute\n\nSend /status in 2-3 minutes to see every source reading.`);
  } else await say(HELP_TEXT);  // /help and anything unknown
}

const HELP_TEXT = "🤖 <b>FresherPilot commands</b>\n\n" +
  "/priority - ⭐ priority jobs you haven't seen or applied to\n" +
  "/jobs - newest jobs you haven't marked yet\n" +
  "/easy - 📱 Easy Apply ones (apply on the phone)\n" +
  "/site - 💻 company-site ones (apply on the laptop)\n" +
  "/dashboard - how many jobs you applied today (and priority ones)\n" +
  "/status - pipeline now: each source's last read, jobs per stage, alerts\n" +
  "/laptopoff - hand everything to the cloud right now (it reads 24/7 anyway)\n" +
  "/claude - talk to Claude Code on your laptop (works while a session runs the link)\n" +
  "/stop - pause alerts\n" +
  "/resume - turn alerts back on\n" +
  "/help - this list\n\n" +
  "New matching jobs arrive here on their own; the buttons under each one mark it Applied / Seen / Not for me.";


// ---------------------------------------------------------------- the minute tick

const STEPS = { blog: srcBlog, telegram: srcTelegram, linkedin: srcLinkedIn, careers: srcCareers, internshala: srcInternshala,
                wellfound: srcWellfound, apify: srcApify };

// ---------------------------------------------------------------- the Claude link (Nov 21 2026)
// /claude -> "System active" if a Claude Code session is polling (scripts/claude_link.py heartbeats through /api/claude/poll), else a clear "not active".
// A reply to that message (or to anything Claude sent) lands in D1 claude_inbox; the session reads it and answers through /api/claude/say.
// Only the owner's chat gets here (the stranger check above), so nobody else can talk to the session.
const CLAUDE_ALIVE_MS = 90e3;
async function ensureClaudeInbox(env) {
  await env.DB.prepare("CREATE TABLE IF NOT EXISTS claude_inbox (id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, text TEXT, tg_id INTEGER, reply_to INTEGER)").run();
}
async function claudeAlive(env) { return now() - (await getState(env, "claude_hb", 0)) < CLAUDE_ALIVE_MS; }
async function claudeRemember(env, id) {
  if (!id) return;
  const l = await getState(env, "claude_msgs", []); l.push(id); await setState(env, "claude_msgs", l.slice(-80));
}
async function claudeTelegram(env, b, m, text, say) {
  const body = text.replace(/^\/claude(@\w+)?/i, "").trim(), alive = await claudeAlive(env);
  if (/^\/claude/i.test(text) && !body) {
    if (!alive) return say("🔴 <b>Claude is not active right now.</b>\nOpen Claude Code on your laptop and tell it: <i>start the Telegram link</i> (or run <code>python -m scripts.claude_link</code>). Then send /claude again.");
    const r = await tg(env, b, "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, parse_mode: "HTML", text: "🟢 <b>System active.</b>\nReply to <b>this message</b> with what you want. Claude gets it and answers here." });
    await claudeRemember(env, r?.result?.message_id);
    return;
  }
  await ensureClaudeInbox(env);
  await env.DB.prepare("INSERT INTO claude_inbox (at, text, tg_id, reply_to) VALUES (?, ?, ?, ?)").bind(now(), (body || text).slice(0, 4000), m.message_id, m.reply_to_message?.message_id || null).run();
  await say(alive ? "✓ Sent to Claude. The answer comes here." : "✓ Saved, but Claude is <b>not active</b> right now. It reads this when a session starts the link.");
}

// ---------------------------------------------------------------- pipeline status (dashboard + /status)

// Where every job is right now, per source and per stage, so a stall is visible at a glance.
async function pipelineStatus(env) {
  const t = now(), H = 3600 * 1000;
  const [ok, err, tg, gh, ap] = await Promise.all([getState(env, "src_ok", {}), getState(env, "src_err", {}),
    getState(env, "tg_quick", {}), getState(env, "gh_read", {}), getState(env, "ap", {})]);
  const per = (await env.DB.prepare(`SELECT source, SUM(found_at > ?) AS f1, COUNT(*) AS f24, SUM(status = 'keep') AS k24,
    MAX(found_at) AS last FROM jobs WHERE found_at > ? GROUP BY source`).bind(t - H, t - 24 * H).all()).results;
  const by = Object.fromEntries(per.map((r) => [r.source, r]));
  const mins = (ms) => (ms ? Math.round((t - ms) / 60000) : null);
  const naukriStart = Object.entries(ap.last || {}).filter(([k]) => k.startsWith("naukri")).map(([, v]) => v).sort().pop();
  const ghTimes = (keys) => Math.max(0, ...keys.map((k) => (gh[k] || 0) * 1000));
  // name, read by, expected minutes between reads, last good read (ms)
  const rows = [
    ["LinkedIn", "GitHub reader (4 machines)", 5, ghTimes(["linkedin_li0", "linkedin_li1", "linkedin_li2", "linkedin_li3", "linkedin"])],
    ["Indeed", "GitHub reader", 8, ghTimes(["indeed", "indeed_ic0", "indeed_ic1"])],
    ["Telegram", "cloud, checked every minute", 2, tg.checked || 0],
    ["Naukri", "cloud via Apify", 8, naukriStart || 0],
    ["Internshala", "cloud", 8, (ok.srcInternshala || {}).at || 0],
    ["Wellfound", "cloud", 16, (ok.srcWellfound || {}).at || 0],
    ["Careers", "cloud (company career pages)", 16, (ok.srcCareers || {}).at || 0],
  ];
  const srcErr = { Telegram: err.srcTelegram, Internshala: err.srcInternshala, Wellfound: err.srcWellfound, Careers: err.srcCareers, Naukri: err.srcApify };
  const sources = rows.map(([name, reader, every, last]) => {
    const age = mins(last), e = srcErr[name];
    const late = age === null || age > every * 2.5;
    return { name, reader, every_min: every, last_read_min: age, last_read_at: last || null, last_new_min: mins((by[name] || {}).last), found_1h: (by[name] || {}).f1 || 0, found_24h: (by[name] || {}).f24 || 0,
             approved_24h: (by[name] || {}).k24 || 0, status: late ? "late" : "ok",
             note: e && (!last || e.at > last) ? `last error ${mins(e.at)} min ago: ${e.error}` : "" };
  });
  const s = await env.DB.prepare(`SELECT
      SUM(found_at > ?) AS found_1h,
      SUM(found_at > ? AND status = 'reject' AND reason LIKE 'Rule:%') AS rule_1h,
      SUM(status = 'new' AND tries < 3) AS waiting,
      MIN(CASE WHEN status = 'new' AND tries < 3 THEN found_at END) AS oldest_waiting,
      SUM(status = 'new' AND tries >= 3) AS stuck,
      SUM(found_at > ? AND status = 'keep') AS kept_1h,
      SUM(found_at > ? AND status = 'reject' AND (reason IS NULL OR reason NOT LIKE 'Rule:%')) AS ai_rejected_1h
    FROM jobs WHERE found_at > ?`).bind(t - H, t - H, t - H, t - H, t - 24 * H).first();
  const a = await env.DB.prepare(`SELECT SUM(at > ?) AS sent_1h, COUNT(*) AS sent_24h, MAX(at) AS last FROM alerts
    WHERE at > ? AND text != '' AND COALESCE(state, '') NOT IN ('old', 'dup')`).bind(t - H, t - 24 * H).first();
  return { now: t, d1: await d1Use(env), sources, stages: { found_1h: s.found_1h || 0, rule_rejected_1h: s.rule_1h || 0, waiting_ai: s.waiting || 0,
           oldest_waiting_min: mins(s.oldest_waiting), stuck_ai: s.stuck || 0, approved_1h: s.kept_1h || 0,
           ai_rejected_1h: s.ai_rejected_1h || 0, alerts_1h: a.sent_1h || 0, alerts_24h: a.sent_24h || 0, last_alert_min: mins(a.last) },
           alerts_paused: !!(await getState(env, "alerts_off", false)), last_error: await getState(env, "last_error", null) };
}

const READER_REPO = CONFIG.reader_repo || "";  // FP_READER_REPO in .env (owner/repo of github_reader/)
const READER_EVERY_MS = 10 * 60 * 1000;

async function dispatchReader(env, b) {
  if (!READER_REPO) return;
  // fast.yml = the target-company searches, the company career sites and a 20 s blog poke (their own workflow, own queue)
  const lastFast = await getState(env, "gh_dispatch_fast", 0);
  if (now() - lastFast >= READER_EVERY_MS) {
    await setState(env, "gh_dispatch_fast", now());
    for (const wf of ["fast.yml", "indeed.yml"]) {  // each has its own queue (concurrency group): one running + one waiting
      await b.fetch(`https://api.github.com/repos/${READER_REPO}/actions/workflows/${wf}/dispatches`, {
        method: "POST", body: JSON.stringify({ ref: "main" }),
        headers: { Authorization: `Bearer ${env.GH_TOKEN}`, Accept: "application/vnd.github+json", "User-Agent": "fresherpilot-cloud",
                   "X-GitHub-Api-Version": "2022-11-28" } }).catch(() => {});
    }
  }
  const last = await getState(env, "gh_dispatch", 0);
  if (now() - last < READER_EVERY_MS) return;
  await setState(env, "gh_dispatch", now());
  const r = await b.fetch(`https://api.github.com/repos/${READER_REPO}/actions/workflows/read.yml/dispatches`, {
    method: "POST", body: JSON.stringify({ ref: "main" }),
    headers: { Authorization: `Bearer ${env.GH_TOKEN}`, Accept: "application/vnd.github+json", "User-Agent": "fresherpilot-cloud",
               "X-GitHub-Api-Version": "2022-11-28" } });
  if (r.status !== 204) throw new Error(`GitHub dispatch HTTP ${r.status}: ${(await r.text()).slice(0, 120)}`);
}

// AI check + alerts. Called by the cron tick AND right after /api/ingest (so a job a reader just found is judged and alerted at once,
// not at the next minute). A 45 s lock keeps the two from judging the same jobs twice.
async function aiAndAlerts(env, b, tight) {
  const lockAt = await getState(env, "ai_lock", 0);
  if (now() - lockAt < 45000) return { kept: [], sent: 0 };
  // nothing to judge and not the minute for the missed-alert sweep: skip the lock (2 writes per tick otherwise)
  const sweepMinute = Math.floor(now() / 60000) % (tight ? 30 : 5) === 0;
  if (!sweepMinute && !(await env.DB.prepare("SELECT 1 AS x FROM jobs WHERE status = 'new' AND tries < 3 LIMIT 1").first())) return { kept: [], sent: 0 };
  await setState(env, "ai_lock", now());
  try {
    // AI check + alerts (also for jobs found before the laptop came back)
    const kept = await aiStep(env, b).catch(() => []);
    let sent = 0;
    for (const j of kept) {
      if (sent >= MAX_ALERTS_PER_RUN || b.left < 3) break;
      if (!isForward(j) && j.posted_days != null && j.posted_days > CONFIG.posted_within_days) continue;
      if (!isForward(j) && alertTooOld(j)) {  // stored and rated, but not worth a Telegram alert any more
        await env.DB.prepare("INSERT OR IGNORE INTO alerts (uid, text, source, state, at) VALUES (?, '', ?, 'old', ?)").bind(j.id, j.source, now()).run();
        continue;
      }
      if (await sendAlert(env, b, { uid: j.id, text: jobText(j), url: j.url, blog_url: j.blog_url, source: j.source, keys: await looseKeys(j), company: j.company, title: j.title, apply_mode: applyMode(j) })) sent++;
      else await tellBot(env, b, j, "✅ passed the AI check, but you were already shown this job (duplicate), so no new alert.");
    }
    if (sent < MAX_ALERTS_PER_RUN && b.left > 6 && Math.floor(now() / 60000) % (tight ? 30 : 5) === 0) {
      const missed = (await env.DB.prepare(`SELECT j.* FROM jobs j LEFT JOIN alerts a ON a.uid = j.id
        WHERE j.status = 'keep' AND a.uid IS NULL AND j.found_at > ? ORDER BY j.found_at DESC LIMIT 6`).bind(now() - DAY).all()).results;
      for (const j of missed) {
        if (sent >= MAX_ALERTS_PER_RUN || b.left < 3) break;
        if (!isForward(j) && ((j.posted_days != null && j.posted_days > CONFIG.posted_within_days) || alertTooOld(j))) {
          await env.DB.prepare("INSERT OR IGNORE INTO alerts (uid, text, source, state, at) VALUES (?, '', ?, 'old', ?)").bind(j.id, j.source, now()).run();
          continue;
        }
        const job = { ...j, facts: JSON.parse(j.facts || "{}"), fitv: JSON.parse(j.fit || "{}") };
        if (await sendAlert(env, b, { uid: j.id, text: jobText(job), url: j.url, blog_url: j.blog_url, source: j.source, keys: await looseKeys(j), company: j.company, title: j.title, apply_mode: applyMode(j) })) sent++;
      }
    }
  return { kept, sent };
  } finally { await setState(env, "ai_lock", 0); }
}

async function tick(env, only = null) {
  const b = new Budget(45);
  const use = await d1Use(env);
  const tight = d1Tight(use);
  if (tight && (await getState(env, "d1_warned", "")) !== use.day) {  // once a day: tell the owner before D1 blocks
    await setState(env, "d1_warned", use.day);
    if (env.TELEGRAM_CHAT_ID) await tg(env, b, "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, parse_mode: "HTML",
      text: `⚠️ <b>Cloud database use is high today</b>: ${Math.round(use.r / 50000)}% of the free reads, ${Math.round(use.w / 1000)}% of the free writes. ` +
            "Extra checks are slowed down. If it reaches 100%, the cloud stops until 05:30 IST; open the laptop app and it takes over." }).catch(() => {});
  }
  // Nov 5 2026: the laptop can't stay on, so the cloud reads all the time (the laptop app only syncs, without
  // pausing this). LinkedIn here was mostly rate-limited (Cloudflare IPs): the GitHub reader does LinkedIn + Indeed.
  const laptopOnline = now() - (await getState(env, "laptop_seen", 0)) < LAPTOP_QUIET_MS;  // only an old always-on laptop
  let added = null;
  if (!laptopOnline || only) {
    const minute = Math.floor(now() / 60000);
    // 8-minute cycle: Apify every 2 min (start a run / read its results: Naukri every ~4 min), Internshala every
    // 4 min, Wellfound and career pages every 8 min. Telegram: a cheap "new post?" check every minute (below).
    const steps = [srcApify, srcInternshala, srcApify, srcWellfound, srcApify, srcInternshala, srcApify, srcCareers];
    let step = (only && STEPS[only]) || steps[minute % steps.length];
    if (!only && await telegramChanged(env, b)) step = srcTelegram;  // a new post: read it now (Apify waits a minute)
    try {
      added = await step(env, b);
      // per-source health for the dashboard's Pipeline tab and /status: when each source last read fine
      const ok = await getState(env, "src_ok", {});
      ok[step.name] = { at: now(), added: added || 0 };
      await setState(env, "src_ok", ok);
    } catch (e) {
      await setState(env, "last_error", `${step.name}: ${String(e).slice(0, 200)}`);
      const bad = await getState(env, "src_err", {});
      bad[step.name] = { at: now(), error: String(e).slice(0, 160) };
      await setState(env, "src_err", bad);
    }
  }
  // FreshersHunt blog: a tiny check every minute (the blog leads the Telegram channel by hours)
  if (!only || only === "blog") {
    const nb = await srcBlog(env, b).catch(async (e) => { await setState(env, "last_error", `srcBlog: ${String(e).slice(0, 200)}`); return 0; });
    if (nb) { const ok = await getState(env, "src_ok", {}); ok.srcBlog = { at: now(), added: nb }; await setState(env, "src_ok", ok); }
  }
  // Laptop off: start the GitHub Actions reader (LinkedIn + Indeed) every 10 min. GitHub's own schedule is
  // unreliable (Nov 5: one run in 6.5 h for "*/10"); this cron fires every minute.
  if (!only && env.GH_TOKEN) await dispatchReader(env, b).catch(async (e) => setState(env, "last_error", `reader: ${String(e).slice(0, 200)}`));
  const { kept, sent } = await aiAndAlerts(env, b, tight);
  // tidy up once a day (all by indexed time columns): jobs > 21 days (= KEEP_JOBS_DAYS), seen ids > 45 days (a
  // repost after that is checked again, the too_old rule drops stale ones), claims past SHOWN_FOR, alerts/actions > 30 days
  if (!only && now() - (await getState(env, "cleanup", 0)) > DAY) {
    await setState(env, "cleanup", now());
    await env.DB.batch([
      env.DB.prepare("DELETE FROM jobs WHERE found_at < ?").bind(now() - 21 * DAY),
      env.DB.prepare("DELETE FROM seen WHERE at < ?").bind(now() - 45 * DAY),
      env.DB.prepare("DELETE FROM claims WHERE at < ?").bind(now() - SHOWN_FOR),
      env.DB.prepare("DELETE FROM alerts WHERE at < ?").bind(now() - 30 * DAY),
      env.DB.prepare("DELETE FROM actions WHERE at < ?").bind(now() - 30 * DAY),
    ]).catch(async (e) => setState(env, "last_error", `cleanup: ${String(e).slice(0, 200)}`));
  }
  return { added, ai_kept: kept.length, alerts: sent, requests_left: b.left };
}

// ---------------------------------------------------------------- HTTP

const json = (d, s = 200) => new Response(JSON.stringify(d), { status: s, headers: { "Content-Type": "application/json" } });
const APPLY_H = { json, now, getState, setState, tg, groq, Budget, esc };

// The reader's "known since" query needs this index (without it every call scans all of `seen`). Created by the
// Worker itself so it lands as soon as D1 accepts reads again; a no-op once it exists.
let indexesOk = false;
async function ensureIndexes(env) {
  if (indexesOk) return;
  try {
    await env.DB.batch([
      env.DB.prepare("CREATE INDEX IF NOT EXISTS seen_at ON seen(at)"),
      env.DB.prepare("CREATE INDEX IF NOT EXISTS claims_at ON claims(at)"),
      env.DB.prepare("CREATE INDEX IF NOT EXISTS alerts_at ON alerts(at)"),
      env.DB.prepare("CREATE INDEX IF NOT EXISTS actions_at ON actions(at)"),
    ]);
    try { await env.DB.prepare("ALTER TABLE alerts ADD COLUMN message_id INTEGER").run(); } catch (_) { /* column exists */ }
    indexesOk = true;
  } catch (_) { /* D1 unavailable: next tick */ }
}

export default {
  async scheduled(_event, env0, ctx) {
    const env = { ...env0, DB: metered(env0.DB) };
    ctx.waitUntil(ensureIndexes(env).then(() => tick(env)).finally(() => flushUse(env)));
  },

  async fetch(req, env0, ctx) {
    const env = { ...env0, DB: metered(env0.DB) };
    try {
      await ensureIndexes(env);
      return await route(req, env, ctx);
    } finally {
      ctx.waitUntil(flushUse(env));
    }
  },
};

async function route(req, env, ctx) {
  {
    const url = new URL(req.url);
    if (url.pathname === "/api/health") return json({ ok: true });
    if (url.pathname === "/app" || url.pathname.startsWith("/app/")) return handleApp(req, env, url, setState, getState, pipelineStatus);  // password dashboard
    if (url.pathname === `/tg/${env.CLOUD_SECRET}` && req.method === "POST") {
      try { await onTelegram(env, await req.json()); }
      catch (e) {  // never make Telegram retry, but say what failed instead of staying silent
        console.error("telegram command failed", String(e && e.stack || e).slice(0, 400));
        try { await tg(env, new Budget(5), "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, text: "⚠️ That command failed: " + String(e && e.message || e).slice(0, 200) }); } catch { /* ignore */ }
      }
      return json({ ok: true });
    }
    if (req.headers.get("X-FP-Secret") !== env.CLOUD_SECRET) return json({ detail: "forbidden" }, 403);
    if (url.pathname.startsWith("/api/apply")) { const ar = await applyRoute(req, env, url, APPLY_H); if (ar) return ar; }
    if (url.pathname === "/api/heartbeat") {
      const hb = req.method === "POST" ? await req.json().catch(() => ({})) : {};
      if (!hb.passive) await setState(env, "laptop_seen", now());  // passive = a manual-mode laptop: don't pause the cloud
      // LinkedIn / Indeed jobs the laptop already read: the GitHub reader skips them
      const seen = (hb.seen || []).slice(0, 400);
      if (seen.length) {
        const t = now();
        await env.DB.batch(seen.map((id) => env.DB.prepare("INSERT OR IGNORE INTO seen (id, at) VALUES (?, ?)").bind(String(id), t)));
      }
      return json({ ok: true, seen: seen.length });
    }
    if (url.pathname === "/api/notify" && req.method === "POST") {  // the laptop's alerts go through here (one dedupe for both)
      const body = await req.json();
      return json({ sent: await sendAlert(env, new Budget(10), body) });
    }
    if (url.pathname === "/api/claim" && req.method === "POST") return json({ fresh: await claim(env, (await req.json()).keys || []) });
    if (url.pathname === "/api/mark" && req.method === "POST") {
      // The app marked jobs applied / seen: Telegram's alerts and /jobs must stop showing them (the app -> Telegram direction;
      // Telegram -> app is /api/actions). "applied" wins over "seen"; "hidden" taps are never overwritten.
      const marks = ((await req.json()).marks || []).filter((m) => Array.isArray(m) && typeof m[0] === "string").slice(0, 400);
      const st = [];
      await ensureApplied(env);
      for (const [uid, what, at, title, company] of marks) {
        // every applied job (also ones never alerted: auto-apply, laptop list) goes into the /dashboard's own table, with its real time
        if (what === "applied") st.push(env.DB.prepare("INSERT OR IGNORE INTO applied (uid, at, title, company) VALUES (?, ?, ?, ?)").bind(uid, +at > 0 ? +at : now(), title || "", company || ""));
        if (what === "applied") st.push(env.DB.prepare("UPDATE alerts SET state = 'applied' WHERE uid = ? AND (state IS NULL OR state = 'seen')").bind(uid));
        else if (what === "seen") st.push(env.DB.prepare("UPDATE alerts SET state = 'seen' WHERE uid = ? AND state IS NULL").bind(uid));
      }
      if (st.length) await env.DB.batch(st);
      return json({ marked: st.length });
    }
    if (url.pathname === "/api/dups") {  // alerts held back as repeats: the app hides the same jobs so list and Telegram match
      const since = +(url.searchParams.get("since") || 0);
      const rows = (await env.DB.prepare("SELECT uid, at FROM alerts WHERE state = 'dup' AND at > ? ORDER BY at LIMIT 1000").bind(since).all()).results;
      return json({ dups: rows });
    }
    if (url.pathname === "/api/actions") {
      const since = +(url.searchParams.get("since") || 0);
      return json({ actions: (await env.DB.prepare(`SELECT a.*, j.title, j.company, j.description FROM actions a
        LEFT JOIN jobs j ON j.id = a.uid WHERE a.n > ? ORDER BY a.n LIMIT 500`).bind(since).all()).results });
    }
    if (url.pathname === "/api/jobs") {  // jobs the cloud found (the laptop merges them when it's back)
      const since = +(url.searchParams.get("since") || 0);
      // only up to the oldest job the cloud's AI hasn't checked yet: the laptop gets each job once, with its verdict
      const pend = await env.DB.prepare("SELECT MIN(found_at) AS m FROM jobs WHERE status = 'new' AND tries < 3").first();
      const until = pend && pend.m ? pend.m : now() + 1;
      const rows = (await env.DB.prepare("SELECT id, source, title, company, location, experience, url, blog_url, posted, posted_days, description, work_type, status, category, reason, fit, facts, found_at, apply_mode, within_min FROM jobs WHERE found_at > ? AND found_at < ? ORDER BY found_at LIMIT 300").bind(since, until).all()).results;
      return json({ jobs: rows });
    }
    if (url.pathname === "/api/usage") {  // AI tokens per day / model / key / step (?days=3)
      const days = Math.min(30, +(url.searchParams.get("days") || 3));
      const from = new Date(now() + 19800000 - (days - 1) * DAY).toISOString().slice(0, 10);
      const rows = (await env.DB.prepare("SELECT day, provider, model, key_no, step, calls, fails, tok_in, tok_out, tok_total, tok_cached FROM ai_usage WHERE day >= ? ORDER BY day, provider, model, key_no, step").bind(from).all()).results;
      return json({ day_is: "IST", groq_limit_per_key_model_per_day: 200000, rows });
    }
    if (url.pathname === "/api/claude/poll") {   // the session's link: heartbeat + new messages after ?after=<id>
      await ensureClaudeInbox(env);
      if (now() - (await getState(env, "claude_hb", 0)) > 30e3) await setState(env, "claude_hb", now());
      const rows = (await env.DB.prepare("SELECT id, at, text, reply_to FROM claude_inbox WHERE id > ? ORDER BY id LIMIT 20").bind(+(url.searchParams.get("after") || 0)).all()).results;
      return json({ ok: true, messages: rows });
    }
    if (url.pathname === "/api/claude/say" && req.method === "POST") {   // Claude's answer to the owner's Telegram (replying to it continues the conversation)
      const body = await req.json().catch(() => ({})), text = String(body.text || "").slice(0, 3900);
      if (!text) return json({ detail: "empty" }, 400);
      const r = await tg(env, new Budget(5), "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, text: "🤖 " + text, ...(body.reply_to ? { reply_to_message_id: body.reply_to } : {}) });
      await claudeRemember(env, r?.result?.message_id);
      return json({ ok: !!r?.ok, message_id: r?.result?.message_id || null, error: r?.ok ? null : r?.description || "send failed" });
    }
    if (url.pathname === "/api/claude/stop") { await setState(env, "claude_hb", 0); return json({ ok: true }); }   // the session says goodbye: /claude shows "not active" at once
    if (url.pathname === "/api/status") {
      const c = await env.DB.prepare("SELECT COUNT(*) AS n, SUM(status='keep') AS k, SUM(status='new') AS p, SUM(status='reject') AS r FROM jobs WHERE found_at > ?").bind(now() - DAY).first();
      return json({ d1: await d1Use(env), laptop_seen: await getState(env, "laptop_seen", 0), jobs: c, last_error: await getState(env, "last_error", null),
                    li_backoff: await getState(env, "li_backoff", 0), naukri: await getState(env, "nk", {}) });
    }
    if (url.pathname === "/api/tick" && req.method === "POST") return json(await tick(env, url.searchParams.get("step")));  // manual run (testing)
    // ---- GitHub Actions reader (github_reader/): reads LinkedIn + Indeed while the laptop is off (Cloudflare's
    // IPs are rate-limited there; GitHub's runners measured 31/32 LinkedIn searches OK, Indeed 360/360, Nov 5).
    if (url.pathname === "/api/reader") {
      const laptopSeen = await getState(env, "laptop_seen", 0);
      const quiet = now() - laptopSeen >= LAPTOP_QUIET_MS || url.searchParams.get("force") === "1";  // force = testing
      const read = await getState(env, "gh_read", {});
      let known = [];
      const asOf = now();
      if (quiet) {
        // The reader keeps what it got and asks only for IDs added since its last round (`since`): sending the whole
        // 21-day list every ~2 min from 3 machines read >5M D1 rows a day (free limit, Nov 5).
        const since = +(url.searchParams.get("since") || 0);
        const boards = (url.searchParams.get("boards") || "LinkedIn,Indeed").split(",").filter((x) => ["LinkedIn", "Indeed", "Careers"].includes(x));
        for (const src of boards) {
          const rows = since
            ? (await env.DB.prepare("SELECT id FROM seen INDEXED BY seen_at WHERE at > ? AND id >= ? AND id < ?")
                .bind(since - 5 * 60000, `${src}:`, `${src};`).all()).results  // only ids added since the last round
            : (await env.DB.prepare("SELECT id FROM seen WHERE id >= ? AND id < ?").bind(`${src}:`, `${src};`).all()).results;  // PK range
          known.push(...rows.map((r) => r.id));
        }
      }
      return json({ quiet, as_of: asOf, laptop_seen: laptopSeen, read, known, li_searches: CONFIG.li_searches, li_companies: CONFIG.li_companies || [], li_company_every_min: CONFIG.li_company_every_min || 8,
                    indeed_roles: CONFIG.indeed_roles || [], places: CONFIG.places || [],
                    posted_within_days: CONFIG.posted_within_days });
    }
    if (url.pathname === "/api/reader/dispatch" && req.method === "POST") {  // test: start the GitHub reader now
      if (!env.GH_TOKEN) return json({ ok: false, error: "GH_TOKEN secret missing" });
      await setState(env, "gh_dispatch", 0);
      try { await dispatchReader(env, new Budget(5)); return json({ ok: true }); }
      catch (e) { return json({ ok: false, error: String(e).slice(0, 300) }); }
    }
    if (url.pathname === "/api/titles" && req.method === "POST") {  // the laptop's free title rules
      const titles = ((await req.json()).titles || []).slice(0, 500);
      return json({ keep: titles.map((t) => !titleExcluded(String(t || ""))) });
    }
    if (url.pathname === "/api/ingest" && req.method === "POST") {
      const body = await req.json();
      const jobs = (body.jobs || []).filter((j) => j && j.id && j.source && j.title).slice(0, 300);
      const added = await addJobs(env, jobs);
      if (body.read) await setState(env, "gh_read", { ...(await getState(env, "gh_read", {})), ...body.read });
      if (added && ctx) ctx.waitUntil((async () => {  // judge + alert now, not at the next cron minute
        const b = new Budget(45);
        await aiAndAlerts(env, b, d1Tight(await d1Use(env))).catch(async (e) => setState(env, "last_error", `ingest-ai: ${String(e).slice(0, 160)}`));
      })());
      return json({ added });
    }
    return json({ detail: "not found" }, 404);
  }
}
export { looseKeys, decide, titleExcluded, boardReject, parsePost, condense };
