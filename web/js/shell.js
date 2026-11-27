/* Shell: top bar, router, "applying" pill, search palette, start-up. Three places only: Now, Jobs, Applying. Everything else hangs off the avatar menu. */
(() => {
  const { $, $$, esc, I, n, store, bus, api, toast, avatar, BOARD } = FP;
  const L = FP.live, D = FP.data;
  const ROUTES = [["now", "Now", "radar"], ["jobs", "Jobs", "briefcase"], ["apply", "Applying", "bolt"], ["settings", "Setup", "settings"], ["profile", "Profile", "user"]];
  const TITLES = Object.fromEntries(ROUTES.map((r) => [r[0], r[1]]));
  const ALIAS = { "": "now", home: "now", today: "now", dashboard: "now", system: "now", autoapply: "apply", account: "settings" };
  let current = null;

  /* ---------------------------------------------------------------- router */
  const parse = () => {
    const [name, ...rest] = location.hash.replace(/^#\/?/, "").split("/"); const key = ALIAS[name] ?? name;
    return { name: FP.views[key] ? key : "now", params: rest.map(decodeURIComponent) };
  };
  async function route() {
    const { name, params } = parse(), root = $("#view");
    if (current && current.name !== name) FP.views[current.name]?.unmount?.();
    const same = current && current.name === name && FP.views[name].update;
    document.body.classList.remove("show-detail"); current = { name, params };
    $$("[data-nav]").forEach((a) => a.classList.toggle("on", a.dataset.nav === name || (name === "profile" && a.dataset.nav === "settings") && false));
    document.title = `${TITLES[name]} · FresherPilot`;
    if (same) return FP.views[name].update(params);
    root.className = "page" + (FP.views[name].full ? " full" : ""); root.innerHTML = ""; root.style.animation = "none"; void root.offsetWidth; root.style.animation = "";
    try { await FP.views[name].mount(root, params); }
    catch (e) { console.error(e); root.innerHTML = `<div class="empty"><div class="art">${I("alert")}</div><h3>This page hit a problem</h3><p>${esc(e.message)}</p><button class="btn" style="margin-top:14px" onclick="location.reload()">Reload</button></div>`; }
    window.scrollTo(0, 0);
  }
  FP.go = (path) => { location.hash = "#/" + path; };
  FP.route = () => current;

  /* ---------------------------------------------------------------- live bits of the bar */
  let stopping = 0;
  const applyState = () => { const a = L.apply || {}, site = a.site || {}; return { a, site, on: !!a.running || !!site.running }; };
  function renderRunPill() {
    const box = $("#runpill"); if (!box) return; const { a, site, on } = applyState();
    if (!on) { stopping = 0; box.hidden = true; return; }
    const cur = a.running ? a.current : site.current, last = (a.running ? a.steps : site.steps || [])?.slice(-1)[0];
    const q = a.running && a.total ? `${Math.min(a.index || 0, a.total)} of ${a.total}` : site.queued ? `${site.queued} more queued` : "";
    const was = stopping && Date.now() - stopping < 15000; box.hidden = false;
    box.innerHTML = `<span class="dot busy"></span><div class="t ellipsis"><b>${was ? "Stopping…" : "Applying"}</b>${cur?.title ? " · " + esc(cur.title) : ""}<small class="ellipsis">${esc([cur?.company, q, last && String(last.text || "").slice(0, 70)].filter(Boolean).join(" · "))}</small></div>
      <a class="btn sm" href="#/apply">Watch</a><button class="btn sm" id="pillStop" ${was ? "disabled" : ""}>Stop</button>`;
    $("#pillStop").onclick = async () => { stopping = Date.now(); try { await api("/api/autoapply/command", { json: { action: "stop" } }); toast("Stopped this batch. Live auto-apply rests 30 min; use “Pause all” to stop everything.", { kind: "good" }); } catch (e) { toast("Stop failed: " + e.message, { kind: "bad" }); } FP.pollNow(); };
  }
  function renderBar() {
    const s = L.status || {}, p = L.pipeline || {}, { a, on } = applyState();
    const conn = $("#conn"), pw = (L.system || {}).power;
    if (conn) {
      const busy = FP.isBusy() || s.check?.running || on;
      const off = pw && !pw.on;
      const label = off ? "Paused" : FP.isBusy() ? "Reading boards" : s.check?.running ? "AI is rating" : on ? "Applying" : "On";
      conn.innerHTML = L.ok === false ? `<span class="dot bad"></span><span class="txt">Can't reach the app</span>`
        : `<span class="dot ${off ? "warn" : busy ? "busy" : "ok"}"></span><span class="txt">${label}</span>
           <button class="btn sm ${off ? "primary" : ""}" id="powerBtn" title="${off ? "Turn reading, AI checks and applying back on" : "Pause everything (Chrome stays open)"}">${off ? "Turn on" : "Pause all"}</button>`;
      const pb = $("#powerBtn");
      if (pb) pb.onclick = async () => {
        try { const st = await api("/api/power", { json: { on: !!off } }); L.system = { ...(L.system || {}), power: st }; toast(st.on ? "System is on" : "Paused: nothing is read, checked or applied. Chrome stays open.", { kind: "good" }); renderBar(); FP.pollNow(); }
        catch (e) { toast("Couldn't switch: " + e.message, { kind: "bad" }); }
      };
    }
    const cnt = FP.newCount?.() || 0, nj = $("#navJobs"); if (nj) { nj.hidden = !cnt; nj.textContent = cnt > 999 ? "999+" : cnt; }
    const need = (a.parked || []).length + ((a.site || {}).needs_you || 0), na = $("#navApply"); if (na) { na.hidden = !need; na.textContent = need; }
    const fb = $("#fetchBtn"); if (fb) { const busy = FP.isBusy(); fb.innerHTML = busy ? `<span class="spinner"></span><span>Looking…</span>` : `${I("refresh")}<span>Find new jobs</span>`; fb.disabled = busy; }
    renderRunPill();
  }
  bus.on("live", renderBar); bus.on("jobs", renderBar);

  /* ---------------------------------------------------------------- theme */
  function theme(t) {
    if (t) store.set("theme", t);
    const cur = store.get("theme", null) || (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");
    document.documentElement.dataset.theme = cur; const b = $("#themeItem"); if (b) b.innerHTML = `${I(cur === "dark" ? "sun" : "moon")} ${cur === "dark" ? "Light mode" : "Dark mode"}`;
  }
  FP.toggleTheme = () => theme((document.documentElement.dataset.theme || "dark") === "dark" ? "light" : "dark");

  function buildShell() {
    const tab = (r) => `<a href="#/${r[0]}" data-nav="${r[0]}">${I(r[2])}<span>${r[1]}</span>${r[0] === "jobs" ? '<span class="count" id="navJobs" hidden></span>' : r[0] === "apply" ? '<span class="count warn" id="navApply" hidden></span>' : ""}</a>`;
    document.body.insertAdjacentHTML("afterbegin", `<div class="topload" id="topload"><i></i></div>
      <header class="bar">
        <a class="brand" href="#/now"><span class="logo"><svg viewBox="0 0 24 24"><path d="M12 3 4 14h6l-1 7 9-12h-6z"/></svg></span><span>FresherPilot</span></a>
        <nav class="tabs" aria-label="Main">${ROUTES.slice(0, 3).map(tab).join("")}</nav>
        <span class="sp"></span>
        <span class="conn" id="conn"></span>
        <button class="btn ghost sm searchbtn" id="cmdkBtn" aria-label="Search">${I("search")}<span class="kbd">Ctrl K</span></button>
        <div class="menu"><button class="btn primary sm fetchbtn" id="fetchBtn"></button></div>
        <div class="menu"><button class="btn ghost icon-only sm" id="userBtn" aria-label="Account" style="width:34px;padding:0"><span id="userAv"></span></button>
          <div class="menu-panel" id="userMenu" hidden>
            <div style="padding:8px 12px 6px"><b id="userName" class="ellipsis" style="display:block">…</b><span class="faint xs">Signed in</span></div>
            <a href="#/settings">${I("settings")} Settings &amp; keys</a><a href="#/profile">${I("user")} Your profile</a>
            <div style="padding:6px 12px"><label class="field" style="gap:4px"><span class="xs">Fetch range</span><select class="select sm" id="fetchRange"><option value="latest">Since last fetch</option><option value="1">Past hour</option><option value="3">Past 3 hours</option><option value="24">Past 24 hours</option><option value="all">All 7 days</option></select></label></div>
            <button class="mi" id="themeItem"></button><button class="mi" id="logoutItem">${I("logout")} Sign out</button></div></div>
      </header>
      <div id="banners"></div><main id="view" class="page"></main>
      <div class="runpill" id="runpill" hidden></div><div class="toasts" id="toasts" aria-live="polite"></div>`);
    $("#fetchRange").value = store.get("range", "latest"); $("#fetchRange").onchange = (e) => store.set("range", e.target.value);
    $("#fetchBtn").onclick = () => FP.startFetch($("#fetchRange").value);
    $("#cmdkBtn").onclick = () => FP.palette(); $("#themeItem").onclick = FP.toggleTheme;
    $("#userBtn").onclick = (e) => { e.stopPropagation(); $("#userMenu").hidden = !$("#userMenu").hidden; };
    document.addEventListener("click", (e) => { if (!e.target.closest(".menu")) $("#userMenu").hidden = true; else if (e.target.closest("#userMenu a")) $("#userMenu").hidden = true; });
    $("#logoutItem").onclick = async () => { try { await api("/api/auth/logout", { method: "POST" }); } catch {} location.href = "/login"; };
    theme();
  }

  /* ---------------------------------------------------------------- search palette (Ctrl K) */
  FP.palette = () => {
    if ($("#palette")) return; const prevFocus = document.activeElement;
    const ov = document.createElement("div"); ov.className = "overlay"; ov.id = "palette";
    ov.innerHTML = `<div class="palette" role="dialog" aria-label="Search"><input id="pq" placeholder="Search jobs, or type what you want to do…" autocomplete="off" spellcheck="false"><div class="res" id="pres"></div><div class="foot"><span><span class="kbd">↑↓</span> move</span><span><span class="kbd">Enter</span> open</span><span><span class="kbd">Esc</span> close</span></div></div>`;
    document.body.appendChild(ov); const q = $("#pq"), res = $("#pres"); q.focus(); let items = [], sel = 0;
    const cmds = [
      ...ROUTES.map((r) => ({ g: "Go to", t: r[1], i: r[2], run: () => FP.go(r[0]) })),
      { g: "Do", t: "Find new jobs now", i: "refresh", run: () => FP.startFetch() }, { g: "Do", t: "Show only new jobs", i: "sparkle", run: () => { store.set("jobs.view", "new"); FP.go("jobs"); } },
      { g: "Do", t: "Switch light / dark", i: "sun", run: FP.toggleTheme },
    ];
    const build = () => {
      const s = q.value.trim().toLowerCase(); items = cmds.filter((x) => !s || x.t.toLowerCase().includes(s));
      if (s.length >= 2) { const found = []; for (const j of D.jobs) { if (j.status === "reject") continue; if (`${j.title} ${j.employer || j.company}`.toLowerCase().includes(s)) { found.push(j); if (found.length >= 8) break; } }
        items.push(...found.map((j) => ({ g: "Jobs", t: j.title, sub: j.employer || j.company, i: "briefcase", r: j.source, run: () => { store.set("sel", j.uid); FP.go("jobs/" + encodeURIComponent(j.uid)); } }))); }
      let last = ""; sel = Math.min(sel, Math.max(0, items.length - 1));
      res.innerHTML = items.length ? items.map((x, k) => `${x.g !== last ? `<div class="grp up">${(last = x.g)}</div>` : ""}<div class="it ${k === sel ? "on" : ""}" data-k="${k}">${I(x.i)}<span class="ellipsis"><b>${esc(x.t)}</b>${x.sub ? ` <span class="faint">· ${esc(x.sub)}</span>` : ""}</span>${x.r ? `<span class="r">${esc(x.r)}</span>` : ""}</div>`).join("") : `<div class="empty" style="padding:24px">Nothing found.</div>`;
      res.querySelector(".it.on")?.scrollIntoView({ block: "nearest" });
    };
    const close = () => { ov.remove(); prevFocus?.focus?.(); }, run = (k) => { const it = items[k]; if (it) { close(); it.run(); } };
    q.oninput = () => { sel = 0; build(); };
    q.onkeydown = (e) => { if (e.key === "ArrowDown") { sel = Math.min(items.length - 1, sel + 1); build(); e.preventDefault(); } else if (e.key === "ArrowUp") { sel = Math.max(0, sel - 1); build(); e.preventDefault(); } else if (e.key === "Enter") run(sel); else if (e.key === "Escape") close(); };
    res.onclick = (e) => { const it = e.target.closest("[data-k]"); if (it) run(+it.dataset.k); }; ov.onmousedown = (e) => { if (e.target === ov) close(); }; build();
  };
  document.addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); $("#palette") ? $("#palette").remove() : FP.palette(); } });

  /* ---------------------------------------------------------------- start-up */
  const LOGO = '<svg viewBox="0 0 24 24"><path d="M12 3 4 14h6l-1 7 9-12h-6z"/></svg>';
  FP.start = async () => {
    const boot = document.createElement("div"); boot.className = "boot"; boot.innerHTML = `<div class="boot-in"><div class="logo">${LOGO}</div><div class="muted" id="bootSub">Starting up…</div></div>`; document.body.appendChild(boot);
    buildShell();
    try {
      await api("/api/health", { quiet: true }); D.me = await api("/api/me", { quiet: true });
      L.pipeline = await api("/api/pipeline", { quiet: true }).catch(() => null); L.status = await api("/api/status", { quiet: true }).catch(() => null);
      FP.jobsLoading = true;   // the job list builds in the background (up to ~50 s after a restart): the app opens at once
      FP.loadJobs().catch((e) => toast(`Couldn't load the job list: ${e.message}`, { kind: "bad" })).finally(() => { FP.jobsLoading = false; bus.emit("jobs", { reason: "load" }); });
    } catch (e) { $("#bootSub").innerHTML = `Couldn't reach the app: ${esc(e.message)}<br><button class="btn" style="margin-top:14px" onclick="location.reload()">Try again</button>`; return; }
    const u = (D.me || {}).user || {}; $("#userName").textContent = u.username || "Account"; $("#userAv").innerHTML = avatar(u.username || "U", "sm");
    const me = D.me || {}, setup = me.setup || {}, missing = [!setup.ai_key && "an AI key (free from Groq)", !setup.resume && "your resume"].filter(Boolean);
    if (missing.length) $("#banners").innerHTML = `<div style="max-width:var(--max);margin:16px auto 0;padding:0 20px"><div class="notice warn">${I("alert")}<div class="grow"><b>One more step:</b> add ${missing.join(" and ")} so the AI can pick the jobs that fit you.</div><a class="btn sm" href="/onboarding">Finish setup</a></div></div>`;
    if (me.extension_token && FP.hasExtension()) FP.toExtension({ type: "jf-set-token", token: me.extension_token }).catch(() => {});
    // an extension older than the app's copy reloads itself once (Chrome never updates an unpacked extension on its own)
    if (FP.hasExtension()) api("/api/extension/version", { quiet: true }).then((v) => {
      const have = document.documentElement.dataset.jobfinderExtension || "";
      if (v?.version && have && have !== v.version && !sessionStorage.getItem("fp.extReloaded")) { sessionStorage.setItem("fp.extReloaded", "1"); FP.toExtension({ type: "jf-reload" }, 4000).catch(() => {}); setTimeout(() => location.reload(), 4000); }
    }).catch(() => {});
    FP.startPolling(); renderBar(); window.addEventListener("hashchange", route); await route();
    boot.classList.add("done"); setTimeout(() => boot.remove(), 500);
    window.addEventListener("online", () => toast("Back online", { kind: "good" })); window.addEventListener("offline", () => toast("You're offline", { kind: "warn" }));
  };
})();
