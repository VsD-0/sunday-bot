const VER = 'sunday-v7';
const STATIC = VER + '-static';
const AUDIO = VER + '-audio';
const DATA = VER + '-data';
const SHELL_URLS = ['./', './index.html', './index.html?source=pwa', './manifest.json', './icon.svg'];

const OFFLINE_SHELL = `<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sunday — офлайн</title><style>
html,body{margin:0;height:100%;background:#17212b;color:#fff;font-family:-apple-system,'Segoe UI',Roboto,sans-serif}
.wrap{height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:18px;padding:24px;text-align:center}
.glyph{font-size:64px;color:#5288c1;font-weight:700}
h1{font-size:20px;margin:0}p{color:#708499;font-size:14px;margin:0;max-width:320px}
button{margin-top:8px;padding:14px 28px;border:none;border-radius:12px;background:#5288c1;color:#fff;font-size:16px;font-weight:600;cursor:pointer}
</style></head><body><div class="wrap">
<div class="glyph">ㅅ</div><h1>Оболочка ещё не закэширована</h1>
<p>Откройте приложение один раз с интернетом и нажмите «⬇ Офлайн-пакет» — после этого оно будет работать полностью без сети.</p>
<button onclick="location.reload()">Повторить</button>
</div><script>window.addEventListener('online',function(){location.reload()});</script></body></html>`;

async function cacheShell() {
    const cache = await caches.open(STATIC);
    await Promise.allSettled(SHELL_URLS.map(u => cache.add(new Request(u, { cache: 'reload' }))));
    if (!(await cache.match('./index.html'))) {
        try {
            const r = await fetch(new Request('./index.html', { cache: 'reload' }));
            if (r && r.ok) await cache.put('./index.html', r.clone());
        } catch (e) {}
    }
    return cache;
}

async function broadcast(msg) {
    const clients = await self.clients.matchAll({ includeUncontrolled: true });
    clients.forEach(c => c.postMessage(msg));
}

self.addEventListener('install', event => {
    event.waitUntil((async () => {
        await cacheShell();
        await self.skipWaiting();
    })());
});

self.addEventListener('activate', event => {
    event.waitUntil((async () => {
        const keys = await caches.keys();
        await Promise.all(keys.filter(k => !k.startsWith(VER)).map(k => caches.delete(k)));
        if (self.registration.navigationPreload) await self.registration.navigationPreload.disable();
        await self.clients.claim();
        await broadcast({ type: 'SW_VERSION', version: VER });
    })());
});

async function trim(name, max) {
    const cache = await caches.open(name);
    const keys = await cache.keys();
    if (keys.length > max) await cache.delete(keys[0]);
}

self.addEventListener('message', event => {
    const data = event.data || {};
    if (data.type === 'SKIP_WAITING') { self.skipWaiting(); return; }
    if (data.type === 'RESET') {
        event.waitUntil((async () => {
            const keys = await caches.keys();
            await Promise.all(keys.map(k => caches.delete(k)));
            await broadcast({ type: 'SW_RESET' });
            await self.registration.unregister();
        })());
        return;
    }
    if (data.type !== 'PRECACHE_OFFLINE' || !Array.isArray(data.urls)) return;
    event.waitUntil((async () => {
        await cacheShell();
        let done = 0, failed = 0;
        const total = data.urls.length;
        for (const url of data.urls) {
            try {
                const req = new Request(url, { mode: 'cors', credentials: 'omit' });
                const res = await fetch(req);
                if (res && (res.ok || res.type === 'opaque')) {
                    const isAudio = url.includes('/api/tts');
                    const cache = await caches.open(isAudio ? AUDIO : DATA);
                    await cache.put(req, res.clone());
                    if (isAudio) await trim(AUDIO, 250); else await trim(DATA, 80);
                } else failed++;
            } catch (e) { failed++; }
            done++;
            if (done % 10 === 0 || done === total) {
                await broadcast({ type: 'OFFLINE_PACK_PROGRESS', text: `Офлайн-пакет: ${done}/${total}` });
            }
        }
        await broadcast({ type: 'OFFLINE_PACK_DONE', failed });
    })());
});

self.addEventListener('fetch', event => {
    const req = event.request;
    if (req.method !== 'GET') return;
    const url = new URL(req.url);

        if (req.mode === 'navigate') {
        event.respondWith((async () => {
            const cache = await caches.open(STATIC);
            // Ищем оболочку по всем возможным ключам
            const candidates = [
                req,
                new Request('./index.html'),
                new Request('./'),
                new Request('./index.html?source=pwa'),
            ];
            let hit = null;
            for (const c of candidates) {
                hit = await cache.match(c, { ignoreSearch: true, ignoreVary: true });
                if (hit) break;
            }
            // Сетевой запрос параллельно — обновляем кэш
            const network = fetch(req, { redirect: 'follow' })
                .then(async res => {
                    if (res && res.ok) {
                        const ct = res.headers.get('content-type') || '';
                        if (ct.includes('text/html')) {
                            await cache.put('./index.html', res.clone());
                        }
                    }
                    return res;
                })
                .catch(() => null);

            if (hit) {
                // Проверяем, что кэш не вернул нам сам sw.js
                const hitCt = hit.headers.get('content-type') || '';
                if (hitCt.includes('text/html') || hitCt === '') {
                    network;
                    return hit;
                }
                // Кэш битый — игнорируем, идём в сеть
            }
            const res = await network;
            if (res && res.ok) {
                const ct = res.headers.get('content-type') || '';
                if (ct.includes('text/html')) return res;
            }
            // Фоллбэк: брендовая офлайн-страница
            return new Response(OFFLINE_SHELL, {
                status: 200,
                headers: { 'Content-Type': 'text/html; charset=utf-8' }
            });
        })());
        return;
    }

    if (url.pathname.includes('/api/tts')) {
        event.respondWith((async () => {
            const cache = await caches.open(AUDIO);
            const hit = await cache.match(req);
            if (hit) return hit;
            try {
                const res = await fetch(req);
                if (res && (res.ok || res.type === 'opaque')) {
                    await cache.put(req, res.clone());
                    await trim(AUDIO, 250);
                }
                return res;
            } catch (e) { return new Response('', { status: 504 }); }
        })());
        return;
    }

    if (url.pathname.includes('/api/')) {
        event.respondWith((async () => {
            const cache = await caches.open(DATA);
            if (!self.navigator.onLine) {
                const hit = await cache.match(req);
                return hit || new Response(JSON.stringify({ error: 'offline', offline: true }), {
                    status: 503, headers: { 'Content-Type': 'application/json' }
                });
            }
            try {
                const res = await fetch(req);
                if (res && res.ok) { await cache.put(req, res.clone()); await trim(DATA, 80); }
                return res;
            } catch (e) {
                const hit = await cache.match(req);
                if (hit) return hit;
                return new Response(JSON.stringify({ error: 'offline', offline: true }), {
                    status: 503, headers: { 'Content-Type': 'application/json' }
                });
            }
        })());
        return;
    }

    if (url.hostname === 'telegram.org') {
        event.respondWith((async () => {
            const cache = await caches.open(STATIC);
            const hit = await cache.match(req);
            if (hit) return hit;
            try {
                const res = await fetch(req);
                if (res) await cache.put(req, res.clone());
                return res;
            } catch (e) {
                return new Response('', { status: 200, headers: { 'Content-Type': 'application/javascript' } });
            }
        })());
        return;
    }

    if (url.origin === self.location.origin) {
        event.respondWith((async () => {
            const cache = await caches.open(STATIC);
            const hit = await cache.match(req, { ignoreSearch: true });
            const network = fetch(req).then(async res => {
                if (res && res.ok) await cache.put(req, res.clone());
                return res;
            }).catch(() => null);
            if (hit) { network; return hit; }
            const res = await network;
            return res || new Response('', { status: 504 });
        })());
    }
});
