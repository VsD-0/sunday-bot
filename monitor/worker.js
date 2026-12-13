export default {
  async scheduled(event, env, ctx) {
    let ok = false;
    try {
      const res = await fetch(env.HEALTH_URL, { signal: AbortSignal.timeout(15000) });
      ok = res.ok;
    } catch (e) { ok = false; }
    const kv = env.MON_KV;
    const prevCons = parseInt((await kv.get("cons")) || "0", 10);
    const prevInc = (await kv.get("incident")) === "1";
    const cons = ok ? 0 : prevCons + 1;
    let inc = prevInc;
    if (ok && prevInc) { inc = false; await tg(env, "✅ Sunday восстановлен: API снова отвечает."); }
    if (!ok && cons >= 2 && !prevInc) { inc = true; await tg(env, "🚨 Sunday не отвечает >2 мин (Render/API). Проверь хостинг."); }
    if (cons !== prevCons) await kv.put("cons", String(cons));
    if (inc !== prevInc) await kv.put("incident", inc ? "1" : "0");
  },
  async fetch(req, env) {
    const u = new URL(req.url);
    if (u.searchParams.get("secret") !== env.RELAY_SECRET) return new Response("forbidden", { status: 403 });
    if (u.searchParams.get("test")) { await tg(env, "🔔 Тест алерта Sunday monitor."); return new Response("test sent"); }
    const form = await req.formData().catch(() => null);
    const type = form ? String(form.get("alertType")) : "";
    const name = form ? String(form.get("monitorFriendlyName")) : "Sunday";
    const msg = type === "1" ? `🚨 UptimeRobot: ${name} DOWN` : type === "2" ? `✅ UptimeRobot: ${name} UP` : `ℹ️ UptimeRobot: ${name}`;
    await tg(env, msg);
    return new Response("ok");
  }
};
async function tg(env, text) {
  for (const chat of (env.ADMIN_CHATS || "").split(",")) {
    if (!chat.trim()) continue;
    await fetch(`https://api.telegram.org/bot${env.BOT_TOKEN}/sendMessage`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_id: chat.trim(), text })
    }).catch(() => {});
  }
}
