const $ = (id) => document.getElementById(id);
const send = (msg) => new Promise((resolve) => chrome.runtime.sendMessage(msg, (res) => resolve(res || { ok: false, error: "No response" })));
const esc = (v) => String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const PROFILE_LABELS = { "personal.pincode": "pincode", "personal.date_of_birth": "date of birth", "personal.gender": "gender", "job_preferences.expected_ctc_lpa": "expected CTC" };
let server = "http://localhost:8000", matchedJob = null, liveOn = true, resumeMode = false, timer = null;

function conn(ok, text) { $("cdot").className = "dot " + (ok ? "ok" : "bad"); $("ctxt").textContent = text; }

async function checkServer() {
  server = (await send({ type: "jf-server" })).data?.server || server;
  $("serverUrl").value = server;
  const res = await send({ type: "jf-status" });
  if (!res.ok) {
    const msg = /sign in/i.test(res.error || "") ? esc(res.error) : `Can't reach the FresherPilot app at ${esc(server)}. Start it with <b>python main.py</b>.`;
    $("server").hidden = false; $("server").innerHTML = `<span class="err">${msg}</span>`;
    conn(false, "Not connected"); $("fill").disabled = true; $("live").hidden = true; return;
  }
  $("server").hidden = true; conn(true, "Connected"); $("fill").disabled = false;
  showMissing(res.data.missing || []); refreshLive(); timer = timer || setInterval(refreshLive, 3000);
}

/* one plain sentence about what the robot is doing, in the same words as the app's Now page */
async function refreshLive() {
  const r = await send({ type: "jf-live" }); const a = r.data; if (!r.ok || !a) return;
  const lv = a.live || {}, site = a.site || {}, cur = a.running ? a.current : site.current, need = (a.parked || []).length;
  liveOn = !!lv.on; resumeMode = !!lv.paused_s;
  let k = "ok", t, s = "";
  if (a.running || site.running) { k = "work"; t = "Applying: " + (cur?.title || "…"); s = [cur?.company, a.total ? `${Math.min(a.index || 0, a.total)} of ${a.total}` : ""].filter(Boolean).join(" · "); }
  else if (need) { k = "wait"; t = `${need} application${need === 1 ? " needs" : "s need"} you`; s = "Open FresherPilot to see what each one needs."; }
  else if (lv.paused_s) { k = "wait"; t = "Live apply is paused"; s = "You pressed Stop. It resumes by itself, or press the button below."; }
  else if (lv.on) { t = "Watching for new approved jobs"; s = lv.note ? lv.note.charAt(0).toUpperCase() + lv.note.slice(1) : "Each one is applied to as it arrives."; }
  else { t = "Live apply is off"; s = "New jobs wait for you in FresherPilot."; }
  $("live").hidden = false; $("state").className = "state " + k; $("state").firstElementChild.className = "dot " + k; $("stT").textContent = t; $("stS").textContent = s;
  $("liveBtn").textContent = resumeMode ? "Resume live apply" : lv.on ? "Turn live apply off" : "Turn live apply on"; $("liveBtn").className = "small" + (!lv.on || resumeMode ? " primary" : "");
  $("stopBtn").hidden = !(a.running || site.running);
}
$("liveBtn").addEventListener("click", async () => { $("liveBtn").disabled = true; await send({ type: "jf-live-set", on: resumeMode ? true : !liveOn }); $("liveBtn").disabled = false; refreshLive(); });
$("stopBtn").addEventListener("click", async () => { await send({ type: "jf-command", action: "stop" }); refreshLive(); });

function showMissing(missing) {
  $("missing").hidden = !missing.length;
  $("missing").textContent = missing.length ? `Add your ${missing.map((m) => PROFILE_LABELS[m] || m).join(", ")} in your profile, so forms asking for them can be filled.` : "";
}
function showResult(s) {
  const box = $("result"); box.hidden = false;
  if (s.errors?.length && !s.found) { box.innerHTML = `<span class="err">${esc(s.errors[0])}</span>`; return; }
  if (!s.found && s.already) { box.innerHTML = `<span class="warn-t">All ${s.already} field(s) on this page already have a value.</span><span class="muted">Tick "replace" to fill them again.</span>`; return; }
  if (!s.found) { box.innerHTML = `<span class="warn-t">No form fields found on this page.</span><span class="muted">Open the application form (press Apply on the job page), wait for it to load, and try again.</span>`; return; }
  box.innerHTML = `<span class="ok-t">Filled ${s.filled + s.files} of ${s.found} field(s)${s.files ? " (including the resume)" : ""}.</span>
    ${s.review ? `<span class="warn-t">${s.review} need your review (orange outline).</span>` : ""}
    ${s.job ? `<span class="muted">Job: ${esc(s.job.title)} · ${esc(s.job.company || "")}</span>` : `<span class="muted">This job isn't in your list; the page's own text was used.</span>`}
    ${s.errors?.length ? `<span class="err">${esc(s.errors[0])}</span>` : ""}`;
  if (s.missing_profile?.length) showMissing(s.missing_profile);
  matchedJob = s.job; $("applied").hidden = !matchedJob;
  const ins = s.job?.instructions;
  if (ins) { const extra = esc([...(ins.links || []), ...(ins.emails || [])].join(", ")); box.insertAdjacentHTML("afterbegin", `<div class="notice">This post has its own way to apply: ${esc(ins.summary || "")}${extra ? `<br>${extra}` : ""}${ins.subject_line ? `<br>Subject: ${esc(ins.subject_line)}` : ""}</div>`); }
}
$("fill").addEventListener("click", async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true }); if (!tab?.id) return;
  $("fill").disabled = true; $("fill").textContent = "Filling… (usually 5–15 s)";
  const res = await send({ type: "jf-fill-tab", tabId: tab.id, overwrite: $("overwrite").checked });
  $("fill").disabled = false; $("fill").textContent = "Fill this page";
  if (!res.ok) { $("result").hidden = false; $("result").innerHTML = `<span class="err">${esc(res.error)}</span><span class="muted">Some pages (Chrome Web Store, browser settings) can't be filled.</span>`; return; }
  showResult(res.data);
});
$("applied").addEventListener("click", async () => { if (!matchedJob) return; const res = await send({ type: "jf-applied", uid: matchedJob.uid }); $("applied").textContent = res.ok ? "Marked as applied ✓" : "Couldn't save"; $("applied").disabled = res.ok; });
$("openApp").addEventListener("click", (e) => { e.preventDefault(); chrome.tabs.create({ url: `${server}/` }); });
$("openProfile").addEventListener("click", (e) => { e.preventDefault(); chrome.tabs.create({ url: `${server}/#/profile` }); });
$("serverUrl").addEventListener("change", async (e) => { await chrome.storage.local.set({ server: e.target.value.trim() || "http://localhost:8000" }); checkServer(); });
checkServer();
