// Mirror of fresherpilot/jobs/jd.py (same weights file): which part of a long post the first AI check reads, and what is left for the second.
import W from "../../fresherpilot/jobs/jd_weights.json";

const HEAD = 350, TAIL = 350, SEG_MAX = 320;
const EMAIL = /[a-z0-9][a-z0-9._%+-]*@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,24}/gi;
const EMAIL_HIDDEN = /[a-z0-9][a-z0-9._%+-]*\s*(?:\(at\)|\[at\]|\{at\}|<at>|\(@\)|\[@\])\s*[a-z0-9-]+(?:\s*(?:\(dot\)|\[dot\]|\{dot\}|<dot>|\(\.\)|\[\.\]|\.)\s*[a-z0-9-]{2,24})+|[a-z0-9][a-z0-9._%+-]* at [a-z0-9-]+ dot [a-z]{2,24}(?: dot [a-z]{2,24})?/gi;
const PHONE = /(?<![0-9a-z/#.,])(?:\+?[0-9]{1,3}[ .-]?)?(?:\(0?[0-9]{2,5}\)[ .-]?)?[0-9](?:[ .-]?[0-9]){8,11}(?![0-9a-z%])/gi;
const LINK = /(?:https?:\/\/|www\.)[^\s<>")]+|(?<![a-z0-9_@.])[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,24}\/[^\s<>")]+/gi;
const BOILER = new Set(W.boiler || []);
const words = (s) => s.toLowerCase().match(/[a-z]+|[0-9]+/g) || [];
const hits = (re, t) => t.match(re) || [];

export function contacts(text) {
  const t = String(text || ""), u = (a) => [...new Set(a)];
  return { emails: u([...hits(EMAIL, t), ...hits(EMAIL_HIDDEN, t)]),
           phones: u(hits(PHONE, t).map((x) => x.trim()).filter((x) => { const n = x.replace(/[^0-9]/g, "").length; return n >= 10 && n <= 13 && !/^[0-9]{6}[ .-][0-9]{6}$/.test(x); })),
           links: u(hits(LINK, t)) };
}
function hasContact(s) {
  if (!/@|\/|www\.|\[at|\(at|\{at|<at| at .* dot |[0-9][0-9 .()+-]{7,}/i.test(s)) return false;
  const c = contacts(s);
  return !!(c.emails.length || c.phones.length || c.links.length);
}
export function clean(text) {
  let t = String(text || "").replace(/[ \t\r ​]+/g, " ");
  t = t.replace(/[•●▪◦‣⁃*#=_~-]{3,}|[•●▪◦‣⁃]/g, " ");
  return t.replace(/ *\n\s*/g, "\n").replace(/ {2,}/g, " ").trim();
}
export function segments(text) {
  const out = [];
  for (const line of clean(text).split("\n")) for (let s of line.split(/(?<=[a-z0-9)][.!?;]) +(?=[A-Z0-9])/)) {
    s = s.trim();
    while (s.length > SEG_MAX) {
      let cut = s.lastIndexOf(" ", SEG_MAX - 1);
      if (cut <= 80) cut = SEG_MAX;
      out.push(s.slice(0, cut).trim()); s = s.slice(cut).trim();
    }
    if (s) out.push(s);
  }
  const seen = new Set(), uniq = [];
  for (const s of out) {
    const k = words(s).join(" ");
    if (k.length > 30 && seen.has(k)) continue;
    seen.add(k); uniq.push(s);
  }
  return uniq;
}
function fingerprint(seg) {
  let h = 0x811c9dc5;
  for (const c of words(seg).join("")) h = Math.imul(h ^ c.charCodeAt(0), 0x01000193) >>> 0;
  return h.toString(16).padStart(8, "0");
}
function score(seg) {
  const w = words(seg).map((x) => !/^[0-9]/.test(x) ? x : x.length === 1 ? "#1" : x.length === 2 ? "#2" : x.length === 4 ? "#4" : "#n");
  const t = new Set(w);
  for (let i = 0; i + 1 < w.length; i++) t.add(w[i] + "_" + w[i + 1]);
  if (!t.size) return W.b - 5;
  let s = 0;
  for (const x of t) s += Object.hasOwn(W.w, x) ? W.w[x] : 0;
  return Math.round((W.b + s / Math.sqrt(t.size)) * 1e6) / 1e6;
}
const join = (segs, idx) => idx.map((i, k) => (k ? (i === idx[k - 1] + 1 ? " / " : " … ") : "") + segs[i]).join("");

const memo = new Map();   // the same post is asked for by the facts, rest and fit steps of one run
export function split(text, limit) {
  const key = limit + "|" + text;
  const hit = memo.get(key);
  if (hit) return hit;
  const out = splitOnce(text, limit);
  if (memo.size > 24) memo.clear();
  memo.set(key, out);
  return out;
}
function splitOnce(text, limit) {
  const t = clean(text);
  if (t.length <= limit) return [t.replace(/\n/g, " / "), ""];
  const segs = segments(t), n = segs.length, pick = new Set();
  let used = 0;
  const add = (i) => {
    if (pick.has(i) || used + segs[i].length + 3 > limit) return;
    pick.add(i); used += segs[i].length + 3;
  };
  const all = [...Array(n).keys()], con = segs.map(hasContact), fp = segs.map(fingerprint);
  for (const [rng, room] of [[all, HEAD], [[...all].reverse(), TAIL]]) {
    let got = 0;
    for (const i of rng) { if (got + segs[i].length > room) break; add(i); got += segs[i].length; }
  }
  for (const i of all) if (con[i]) { add(i); if (i) add(i - 1); }
  const sc = segs.map((s, i) => score(s) - (BOILER.has(fp[i]) ? 9 : 0));
  for (const i of [...all].sort((a, b) => sc[b] - sc[a] || a - b)) add(i);
  return [join(segs, all.filter((i) => pick.has(i))), join(segs, all.filter((i) => !pick.has(i) && (con[i] || !BOILER.has(fp[i]))))];
}
