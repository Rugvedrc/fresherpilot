// Cloud side of the laptop's company-site applier: the AI proxy, the OTP relay through Telegram, notifications.
// (The GitHub-hosted apply runner, its queue dispatch, the 🤖 button and /apply commands were removed Nov 18: unused.)
//   a portal asks for a verification code or link -> runner POSTs otp/request -> Telegram -> the owner replies -> runner GETs otp

let ready = false;
export async function ensureApply(env) {
  if (ready) return;
  await env.DB.batch([
    env.DB.prepare("CREATE TABLE IF NOT EXISTS apply_otp (req TEXT PRIMARY KEY, queue_id INTEGER, kind TEXT, hint TEXT, domain TEXT, code TEXT, at INTEGER)"),
  ]);
  ready = true;
}

export async function applyRoute(req, env, url, H) {
  const p = url.pathname;
  if (!p.startsWith("/api/apply")) return null;
  await ensureApply(env);
  const { json } = H;
  const t = H.now();
  const body = req.method === "POST" ? await req.json().catch(() => ({})) : {};

  if (p === "/api/apply/notify" && req.method === "POST") {   // the Gmail watcher forwards codes / verification links to Telegram
    await H.tg(env, new H.Budget(5), "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, text: String(body.text || "").slice(0, 900), parse_mode: "HTML", disable_web_page_preview: true,
      ...(/^[A-Za-z0-9]{4,10}$/.test(String(body.copy || "")) ? { reply_markup: { inline_keyboard: [[{ text: `📋 Copy ${body.copy}`, copy_text: { text: String(body.copy) } }]] } } : {}) });
    return json({ ok: true });
  }
  if (p === "/api/apply/otp/request" && req.method === "POST") {
    const reqId = `${+body.id || 0}-${t}`;
    await env.DB.prepare("INSERT INTO apply_otp (req, queue_id, kind, hint, domain, at) VALUES (?, ?, ?, ?, ?, ?)").bind(reqId, +body.id || 0, String(body.kind || "code"), String(body.hint || "").slice(0, 200), String(body.domain || ""), t).run();
    await H.setState(env, "apply_otp_open", { req: reqId, at: t });
    if (body.kind === "login") {   // the local runner's Chrome is logged out of a job portal: one-time sign-in by the owner (no reply needed)
      await H.tg(env, new H.Budget(5), "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, parse_mode: "HTML",
        text: `🔑 Please sign in to <b>${H.esc(body.domain || "the portal")}</b> in the Chrome window that opened on your laptop (only needed once). I carry on by myself afterwards.` });
      return json({ req: reqId });
    }
    const what = body.kind === "link" ? "the <b>verification link</b> from the email" : "the <b>verification code</b>";
    await H.tg(env, new H.Budget(5), "sendMessage", { chat_id: env.TELEGRAM_CHAT_ID, parse_mode: "HTML",
      text: `🔐 <b>${H.esc(body.domain || "A portal")}</b> needs ${what} (it was emailed to you).\n${body.hint ? H.esc(String(body.hint).slice(0, 160)) + "\n" : ""}Reply here with just the ${body.kind === "link" ? "link" : "code"} — I wait about 10 minutes.` });
    return json({ req: reqId });
  }
  if (p === "/api/apply/otp") {
    const row = await env.DB.prepare("SELECT code FROM apply_otp WHERE req = ?").bind(url.searchParams.get("req") || "").first();
    return json({ code: row && row.code ? row.code : null });
  }

  if (p === "/api/apply/ai" && req.method === "POST") {   // the runner's text AI (keys stay here; usage is logged under step "apply")
    try {
      const items = await H.groq(env, new H.Budget(12), String(body.system || ""), String(body.user || "").slice(0, 14000), body.schema, "apply", true, body.effort || "low");
      return json({ r: items });
    } catch (e) { return json({ r: null, error: String(e && e.message || e).slice(0, 200) }, 200); }
  }

  return json({ detail: "not found" }, 404);
}

// A code or link typed to the bot while a portal waits for it (the laptop runner asks, the owner replies here).
export async function applyTelegram(env, b, m, say, H) {
  await ensureApply(env);
  const text = String(m.text || "").trim();
  const open = await H.getState(env, "apply_otp_open", null);
  const waiting = open && H.now() - open.at < 12 * 60000;
  if (waiting && text && !text.startsWith("/")) {
    const link = text.match(/https?:\/\/\S+/);
    const code = text.match(/^(?:code[:\s]*)?([A-Za-z0-9]{4,10})$/i);
    const val = link ? link[0] : code ? code[1] : "";
    if (val) {
      await env.DB.prepare("UPDATE apply_otp SET code = ? WHERE req = ?").bind(val, open.req).run();
      await H.setState(env, "apply_otp_open", null);
      await say("👍 Got it, passing it on.");
      return true;
    }
  }
  return false;
}
