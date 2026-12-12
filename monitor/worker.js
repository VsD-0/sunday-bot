export default {
  async scheduled(event, env, ctx) {
    let ok = false;
    try {
      const res = await fetch(env.HEALTH_URL, { signal: AbortSignal.timeout(15000) });
      ok = res.ok;
    } catch (e) { ok = false; }
    const kv = env.MON_KV;
    let cons = parseInt((await kv.get("cons")) || "0", 10);
    const incident = (await kv.get("incident")) === "1";
    if (ok) {
      cons = 0;
      if (incident) { await kv.put("incident", "0"); await tg(env, "✅ Sunday восстановлен: API снова отвечает."); }
    } else {
      cons += 1;
      if (cons >= 2 && !incident) { await kv.put("incident", "1"); await tg(env, "🚨 Sunday не отвечает >2 мин (Render/API). Проверь хостинг."); }
    }
    await kv.put("cons", String(cons));
  },
  async fetch(req, env) {
    const u = new URL(req.url);
    if (u.searchParams.get("secret") !== env.RELAY_SECRET) return new Response("forbidden", { status: 403 });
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
