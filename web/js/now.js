/* NOW: one sentence that says what is going on, four stations that show where every job is, and what needs you. Replaces Today / Stats / Control room. */
(() => {
  const { $, $$, esc, I, n, bus, api, when, clock, avatar, store, toast, BOARD } = FP;
  const L = FP.live;
  let root, today = null, timer = null, offs = [], open = store.get("now.open", null);

  /* "New" = approved, not opened yet, posted in the last 30 h: the same rule as the Telegram alerts */
  const ageH = (j) => {
    const p = Date.parse(j.posted || "");
    if (String(j.posted || "").includes("T") && !isNaN(p)) return (Date.now() - p) / 3.6e6;
    const d = j.posted_days === null || j.posted_days === undefined || j.posted_days === "" ? null : +j.posted_days;
    if (d !== null && d >= 1) return d * 24;
    const f = Date.parse(j.first_seen || ""); return isNaN(f) ? 999 : (Date.now() - f) / 3.6e6;
  };
  FP.isFresh = (j) => j.status === "keep" && !j.visited_at && !j.application && ageH(j) <= 30;
  FP.freshJobs = () => FP.data.jobs.filter(FP.isFresh).sort((a, b) => (Date.parse(b.first_seen || 0) || 0) - (Date.parse(a.first_seen || 0) || 0));
  FP.newCount = () => FP.freshJobs().length;

  const foundToday = () => FP.data.jobs.filter((j) => j.status !== "reject" && Date.now() - Date.parse(j.first_seen || 0) < 864e5).length;
  const appliedToday = () => { const d = new Date().toDateString(); return FP.data.jobs.filter((j) => j.application && j.application.status === "applied" && new Date(j.application.applied_at).toDateString() === d).length; };
  const ago = (iso) => (iso ? when(iso) : "never");
  const hhmm = (sec) => new Date(sec * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

  /* ---------------------------------------------------------------- what is true right now */
  function facts() {
    const s = L.status || {}, p = L.pipeline || {}, a = L.apply || {}, site = a.site || {}, t = today || {};
    const boards = (s.live || {}).boards || {}, busy = (s.live || {}).busy || [], rate = p.rate || {}, chk = s.check || {};
    const lastRead = Math.max(0, ...Object.values(boards).map((b) => Date.parse(b.at || 0) || 0));
    const bad = Object.entries(boards).filter(([, b]) => b.error).map(([k]) => BOARD[k] || k);
    const paused = (rate.paused_until || chk.paused_until || 0) * 1000 > Date.now() ? Math.max(rate.paused_until || 0, chk.paused_until || 0) : 0;
    const err = rate.error || chk.error || "";
    const applying = !!a.running || !!site.running, cur = a.running ? a.current : site.current;
    const needs = t.needs_you || [], failed = t.failed || [], live = a.live || {};
    const extOk = a.ext_poll_s !== null && a.ext_poll_s !== undefined && a.ext_poll_s <= 90;   // the extension asks the app for work every ~30 s
    return { s, p, a, site, boards, busy, rate, chk, lastRead, bad, paused, err, applying, cur, needs, failed, live, extOk, fetching: FP.isBusy(), fresh: FP.newCount(), t };
  }

  function headline(f) {
    const J = (b, h, sub, acts = "") => `<span class="badge ${b}"><span class="dot ${b === "ok" ? "ok" : b === "work" ? "busy" : b === "wait" ? "warn" : "bad"}"></span>${esc({ ok: "All good", work: "Working", wait: "Needs a look", bad: "Stuck" }[b])}</span><h1>${h}</h1><p>${sub}</p><div class="acts">${acts}</div>`;
    const jobsBtn = `<a class="btn primary lg" href="#/jobs">${I("briefcase")} See new jobs${f.fresh ? ` (${n(f.fresh)})` : ""}</a>`;
    const pw = (L.system || {}).power;
    if (pw && !pw.on) return J("wait", "The system is paused", `Nothing is read, checked or applied since ${hhmm(pw.since)}. Chrome stays open. Press <b>Turn on</b> in the top bar to carry on.`, jobsBtn);
    if (L.ok === false) return J("bad", "I can't reach the app", "The local app stopped answering. This page keeps trying and will recover on its own. If it doesn't, start <code>python main.py</code> again.", `<button class="btn lg" onclick="location.reload()">Reload</button>`);
    if (f.needs.length) return J("wait", `${f.needs.length} application${f.needs.length === 1 ? " needs" : "s need"} you`, "The robot got to a step only you can do (a code, a question, a sign-in). Each card below says what.", `<a class="btn primary lg" href="#needs">${I("hand")} Show me</a>${jobsBtn.replace("btn primary", "btn")}`);
    if (f.err) return J("bad", "The AI check has a problem", esc(String(f.err).slice(0, 160)) + ". New jobs are waiting until it recovers.", `<button class="btn lg" data-open="check">${I("search")} Details</button>`);
    if (f.paused) return J("wait", "The AI is resting until " + hhmm(f.paused), "Its free daily limit ran out. Jobs keep arriving and get rated after that. Nothing is lost.", `<button class="btn lg" data-open="check">${I("search")} Details</button>`);
    if (f.applying) return J("work", `Applying: ${esc(f.cur?.title || "…")}`, `${esc(f.cur?.company || "")}${f.cur?.company ? " · " : ""}${f.a.running ? "in your browser" : "on a company site"}${f.a.total && f.a.running ? ` · ${Math.min(f.a.index || 0, f.a.total)} of ${f.a.total}` : ""}`, `<a class="btn primary lg" href="#/apply">${I("play")} Watch it</a>`);
    if (f.fetching) return J("work", "Looking for new jobs", f.busy.length ? "Reading " + esc(f.busy.map((b) => BOARD[b] || b).join(", ")) + "…" : "Reading every board once.", jobsBtn);
    if (f.live.on && !f.extOk) return J("wait", "Chrome isn't connected", "New Easy Apply jobs are applied to automatically, but that needs Chrome open with the FresherPilot extension. Open Chrome (or reload the extension in <code>chrome://extensions</code>) and this turns green by itself.", jobsBtn);
    const n1 = f.fresh;
    const parts = (L.system || {}).parts || [], cloud = parts.find((x) => x.name === "cloud"), cov = parts.find((x) => x.name === "coverage");
    if (cov && cov.state === "late") return J("wait", "Some boards bring fewer jobs than usual", esc(cov.detail) + ". Jobs posted meanwhile can be missed.", jobsBtn);
    const proof = cloud ? ` (${cloud.detail})` : "";
    return J(cloud && cloud.state === "down" ? "wait" : "ok", (n1 ? `${n(n1)} new job${n1 === 1 ? " is" : "s are"} ready for you.` : "Nothing new right now.") + esc(proof),
      f.live.on ? "New approved jobs are applied to automatically as they arrive: Easy Apply jobs in your Chrome, company-site jobs in their own Chrome window. A job counts as applied only when the board confirms it." : "Automatic applying is off. Turn it on in Applying to apply to new approved jobs as they arrive.", jobsBtn);
  }

  /* ---------------------------------------------------------------- the four stations */
  function stations(f) {
    const down = L.ok === false;
    const find = down ? ["bad", "–", "Can't reach the app"]
      : f.fetching || f.busy.length ? ["work", n(f.busy.length || 1), `Reading ${f.busy.map((b) => BOARD[b] || b).join(", ") || "boards"}…`]
      : f.bad.length ? ["wait", n(Object.keys(f.boards).length), `${f.bad.join(", ")} had a problem on the last read`]
      : ["ok", n(foundToday()), "jobs found in the last 24 h"];
    const waiting = f.rate.running ? Math.max(0, (f.rate.total || 0) - (f.rate.done || 0)) : f.rate.waiting || 0;
    const check = f.err ? ["bad", n(waiting), "AI check problem: " + String(f.err).slice(0, 70)]
      : f.paused ? ["wait", n(waiting), "AI limit reached, resumes " + hhmm(f.paused)]
      : f.rate.running ? ["work", n(waiting), `AI is rating: ${n(f.rate.done)} of ${n(f.rate.total)} done`]
      : waiting ? ["wait", n(waiting), "waiting for the AI to rate them"] : ["ok", "0", "everything is rated and filtered"];
    const match = FP.jobsLoading ? ["work", "…", "loading your job list"] : f.fresh ? ["ok", n(f.fresh), "new jobs for you (last 30 h)"] : ["ok", "0", "no new jobs right now"];
    const applied = Math.max(appliedToday(), (f.t.counts || {}).applied ?? 0);
    const apply = f.applying ? ["work", n(applied), `Applying: ${f.cur?.title || "…"}`.slice(0, 80)]
      : f.needs.length ? ["wait", n(applied), `${f.needs.length} need${f.needs.length === 1 ? "s" : ""} you`]
      : f.live.on && !f.extOk ? ["wait", n(applied), "applied today · waiting for Chrome"]
      : f.live.paused_s ? ["wait", n(applied), "applied today · live apply paused after Stop"]
      : ["ok", n(applied), f.live.on ? "applied today · live apply is on" : "applied today · live apply is off"];
    const icons = ["radar", "funnel", "sparkle", "bolt"], names = ["Find", "Check", "Match", "Apply"];
    return [find, check, match, apply].map(([st, big, what], i) => {
      const k = ["find", "check", "match", "apply"][i], flow = st === "work" || (i < 3 && [find, check, match][i][0] === "work");
      return `<button class="stn ${st}${flow ? " flow" : ""}${open === k ? " on" : ""}" data-open="${k}" aria-expanded="${open === k}"><div class="node">${I(icons[i])}</div><div class="name">${names[i]}</div><div class="big num">${big}</div><div class="what">${esc(what)}</div><span class="more">${open === k ? "Hide" : "Details"}</span></button>`;
    }).join("");
  }

  /* ---------------------------------------------------------------- the details panel under the track */
  function look(f) {
    if (!open) return "";
    const kv = (a) => `<div class="kv">${a.map(([b, s]) => `<div><b>${b}</b><span>${esc(s)}</span></div>`).join("")}</div>`;
    let title = "", body = "";
    if (open === "find") {
      title = "Where jobs come from";
      const rows = Object.entries(f.boards).sort((a, b) => (Date.parse(b[1].at || 0) || 0) - (Date.parse(a[1].at || 0) || 0)).map(([k, b]) => `<div class="src-row"><span class="dot ${b.busy ? "busy" : b.error ? "warn" : "ok"}"></span><b>${esc(BOARD[k] || k)}</b><span class="faint">${b.error ? esc(String(b.error).slice(0, 80)) : b.added ? `${b.added} new last time` : "nothing new last time"}</span><span class="when">${b.busy ? "reading now" : ago(b.at)}</span></div>`);
      body = (rows.length ? rows.join("") : `<p class="muted">The cloud reads LinkedIn, Indeed, Naukri, Telegram, Internshala and company pages around the clock and sends what it finds here. This list shows what <b>this computer</b> read itself.</p>`)
        + `<div style="margin-top:12px"><button class="btn sm" data-fetch>${I("refresh", "sm")} Look now</button></div>`;
    } else if (open === "check") {
      title = "How jobs are checked";
      const cats = Object.entries(FP.data.meta.rejected_by_category || {}).sort((a, b) => b[1] - a[1]).slice(0, 6);
      body = kv([[n(FP.data.meta.total_kept ?? FP.data.jobs.filter((j) => j.status === "keep").length), "passed your rules and the AI"], [n(FP.data.meta.total_rejected ?? 0), "filtered out (wrong level, stack, city…)"], [f.rate.running ? `${n(f.rate.done)}/${n(f.rate.total)}` : n(f.rate.waiting || 0), f.rate.running ? "rated right now" : "waiting for the AI"]])
        + (cats.length ? `<div class="up" style="margin:16px 0 6px">Why jobs were filtered out</div>${cats.map(([c, v]) => `<div class="src-row"><span>${esc(FP.CATEGORY[c] || c)}</span><span class="when">${n(v)}</span></div>`).join("")}` : "");
    } else if (open === "match") {
      title = "Jobs that fit you";
      const j = FP.data.jobs.filter((x) => x.status === "keep");
      body = kv([[n(f.fresh), "new in the last 30 h"], [n(j.filter((x) => x.ai_fit === "strong").length), "strong skill fit"], [n(j.filter((x) => x.apply_mode === "easy").length), "can be applied with one click (Easy Apply)"], [n(j.filter((x) => x.application).length), "you have applied to"]])
        + `<div style="margin-top:12px"><a class="btn sm" href="#/jobs">Open Jobs</a></div>`;
    } else {
      title = "How applying works";
      const lv = f.live, pa = f.p.apply || {};
      body = kv([[lv.on ? "On" : "Off", "live Easy Apply: every new Easy Apply job is applied to the moment it arrives"], [f.extOk ? "Connected" : "Not connected", "Chrome extension (it does the clicking)"], [n(pa.ready ?? 0), "approved jobs still waiting to be applied to"], [n(f.site.queued || 0), "waiting for the company-site runner"]])
        + `<div class="row" style="margin-top:12px"><button class="btn sm ${lv.on ? "" : "primary"}" data-live="${lv.on ? 0 : 1}">${lv.on ? "Turn live apply off" : "Turn live apply on"}</button>${lv.paused_s ? `<button class="btn sm" data-live="1">Resume now</button>` : ""}<a class="btn sm" href="#/apply">Open Applying</a></div>${lv.note ? `<p class="faint small" style="margin-top:10px">Live apply: ${esc(lv.note)}${lv.started ? ` · ${lv.started} started since the app began` : ""}</p>` : ""}`;
    }
    return `<div class="card look"><h3>${esc(title)}</h3>${body}</div>`;
  }

  /* ---------------------------------------------------------------- lists */
  const REASON_HELP = "Answer here and it carries on in the same window.";
  function needsHtml(list) {
    if (!list.length) return "";
    return `<section class="sect" id="needs"><h2>${I("hand")} Needs you <span class="chip warn">${list.length}</span></h2><div class="card">${list.map((x) => `<div class="item">${avatar(x.company || x.title)}<div class="grow"><div class="ellipsis" style="font-weight:650">${esc(x.title || x.uid)}</div><div class="small muted">${esc(x.why || "")}${x.company ? " · " + esc(x.company) : ""}</div>
      ${x.kind === "site" ? `<div class="row" style="gap:6px;margin-top:8px"><input class="input sm" data-ans="${esc(x.uid)}" placeholder="${esc(REASON_HELP)}" style="max-width:320px"><button class="btn sm" data-answer="${esc(x.uid)}">Send</button><button class="btn sm" data-cont="${esc(x.uid)}">Continue</button></div>` : ""}</div>
      ${x.kind === "board" ? `<button class="btn sm primary" data-p="continue" data-uid="${esc(x.uid)}">Continue</button><button class="btn sm" data-p="skip" data-uid="${esc(x.uid)}">Skip</button>` : x.url ? `<a class="btn sm" href="${esc(FP.safeUrl(x.url))}" target="_blank" rel="noopener">Open page</a>` : ""}${x.kind === "site" ? `<button class="btn sm" data-dismiss="${esc(x.uid)}">Dismiss</button>` : ""}</div>`).join("")}</div></section>`;
  }
  function freshHtml() {
    const list = FP.freshJobs();
    if (!list.length) return `<div class="card"><div class="empty" style="padding:30px 10px"><div class="art">${I("check")}</div><h3>${FP.jobsLoading ? "Loading your jobs…" : "Nothing new right now"}</h3><p>${FP.jobsLoading ? "This takes a moment after a restart." : "The cloud keeps reading. New matches show up here and on Telegram."}</p></div></div>`;
    return `<div class="card">${list.slice(0, 6).map((j) => `<a class="item" href="#/jobs/${encodeURIComponent(j.uid)}">${avatar(j.employer || j.company)}<div class="grow"><div class="ellipsis" style="font-weight:650">${esc(j.title)}</div><div class="small muted ellipsis">${esc(j.employer || j.company || "")} · ${esc(j.source)} · ${esc(FP.postedLabel(j))}</div></div>${j.apply_mode === "easy" ? '<span class="chip good">Easy Apply</span>' : ""}</a>`).join("")}${list.length > 6 ? `<div style="padding-top:12px"><a class="link" href="#/jobs">See all ${n(list.length)}</a></div>` : ""}</div>`;
  }
  function feedHtml() {
    const ev = (FP.feed || []).filter((e) => e.text).slice(0, 9);
    return `<div class="card feed">${ev.length ? ev.map((e) => `<div class="ev ${e.kind || ""}"><time>${clock(e.at).slice(0, 5)}</time><div class="t">${esc(e.text)}${e.sub ? `<div class="s">${esc(e.sub)}</div>` : ""}</div></div>`).join("") : `<p class="muted" style="padding:6px 0">Things that happen will show up here.</p>`}</div>`;
  }
  function failedHtml(list) {
    if (!list.length) return "";
    return `<section class="sect"><details><summary class="link">${list.length} application${list.length === 1 ? "" : "s"} did not go through. Why, and a retry button</summary><div class="card" style="margin-top:10px">${list.map((x) => `<div class="item"><div class="grow"><div class="ellipsis" style="font-weight:650">${esc((x.title || (x.uid || "").split(":").slice(-1)[0]).slice(0, 60) || x.uid)}</div><div class="small muted">${esc(x.company ? x.company + " · " : "")}${esc(x.reason || "")} · ${esc(when(x.at))}</div></div>${x.has_shot ? `<a class="btn sm" href="/api/failures/shot?id=${encodeURIComponent(x.id)}" target="_blank">Screenshot</a>` : ""}${x.url ? `<button class="btn sm" data-retry="${esc(x.uid)}" data-url="${esc(x.url)}">Retry</button>` : ""}<button class="btn sm" data-dismiss="${esc(x.uid)}">Dismiss</button></div>`).join("")}</div></details></section>`;
  }

  /* ---------------------------------------------------------------- paint (each region only when it changed: no flashing) */
  function set(id, html) { const el = $("#" + id, root); if (el && el._h !== html) { el._h = html; el.innerHTML = html; } }
  function paint() {
    if (!root?.isConnected) return; const f = facts();
    set("say", headline(f)); set("track", stations(f)); set("look", look(f)); set("needsBox", needsHtml(f.needs)); set("freshBox", freshHtml()); set("feedBox", feedHtml()); set("failedBox", failedHtml(f.failed));
    const lv = $("#liveSw", root); if (lv) { const h = `${f.live.on ? "On" : "Off"}`; if (lv._h !== h + f.live.paused_s) { lv._h = h + f.live.paused_s; lv.className = "chip " + (f.live.on ? "good" : ""); lv.innerHTML = `<span class="dot ${f.live.on ? "ok" : ""}"></span> Live apply · ${h}`; lv.dataset.live = f.live.on ? 0 : 1; } }
  }
  async function loadToday() { try { today = await api("/api/today", { quiet: true }); paint(); } catch {} }

  FP.views.now = {
    mount(el) {
      root = el;
      root.innerHTML = `<div class="say" id="say"></div><div class="track" id="track"></div><div id="look"></div>
        <div class="row" style="margin-top:18px;justify-content:center"><button class="chip" id="liveSw" title="Apply to new Easy Apply jobs the moment they arrive, without waiting for you"></button></div>
        <div id="needsBox"></div>
        <div class="two"><section><h2 style="font-size:17px;margin-bottom:12px">New for you</h2><div id="freshBox"></div></section><section><h2 style="font-size:17px;margin-bottom:12px">What just happened</h2><div id="feedBox"></div></section></div><div id="failedBox"></div>`;
      paint(); loadToday(); timer = setInterval(loadToday, 6000);
      offs.push(bus.on("live", paint), bus.on("jobs", paint), bus.on("feed", paint));
      root.onclick = async (e) => {
        const t = (s) => e.target.closest(s);
        const o = t("[data-open]"); if (o) { open = open === o.dataset.open ? null : o.dataset.open; store.set("now.open", open); return paint(); }
        if (t("[data-fetch]")) return FP.startFetch();
        const lv = t("[data-live]"); if (lv) { try { await api("/api/autoapply/live", { json: { on: lv.dataset.live === "1" } }); toast(lv.dataset.live === "1" ? "New Easy Apply jobs will be applied to automatically." : "Automatic applying is off.", { kind: "good" }); FP.pollNow(); } catch (x) { toast(x.message, { kind: "bad" }); } return; }
        const p = t("[data-p]"); if (p) { p.disabled = true; try { await api("/api/autoapply/command", { json: { action: p.dataset.p, uid: p.dataset.uid } }); } catch (x) { toast(x.message, { kind: "bad" }); } return loadToday(); }
        const dm = t("[data-dismiss]"); if (dm) { dm.disabled = true; try { await api("/api/failures/dismiss", { json: { uid: dm.dataset.dismiss } }); } catch (x) { toast(x.message, { kind: "bad" }); } return loadToday(); }
        const rt = t("[data-retry]"); if (rt) { rt.disabled = true; try { await api("/api/failures/retry", { json: { uid: rt.dataset.retry, url: rt.dataset.url } }); toast("Queued again", { kind: "good" }); } catch (x) { toast(x.message, { kind: "bad" }); } return loadToday(); }
        const an = t("[data-answer]"); if (an) { const v = $(`[data-ans="${CSS.escape(an.dataset.answer)}"]`, root)?.value.trim(); if (!v) return; try { await api("/api/site/answer", { json: { uid: an.dataset.answer, answers: { answer: v, code: v } } }); toast("Sent. It carries on.", { kind: "good" }); } catch (x) { toast(x.message, { kind: "bad" }); } return loadToday(); }
        const ct = t("[data-cont]"); if (ct) { try { await api("/api/site/answer", { json: { uid: ct.dataset.cont, cmd: "continue" } }); toast("Told it to continue", { kind: "good" }); } catch (x) { toast(x.message, { kind: "bad" }); } return loadToday(); }
        const h = t('a[href="#needs"]'); if (h) { e.preventDefault(); $("#needs", root)?.scrollIntoView({ behavior: "smooth" }); }
      };
    },
    unmount() { clearInterval(timer); offs.forEach((f) => f()); offs = []; },
  };
})();
