const VER = 'sunday-v11';
const STATIC = VER + '-static';
const AUDIO = VER + '-audio';
const DATA = VER + '-data';
const WIDGET = 'sunday-widget';
const WAUTH = 'sunday-widget-auth';
const KEEP = new Set([WIDGET, WAUTH]);
const SHELL_URLS = ['./', './index.html', './index.html?source=pwa', './manifest.json', './icon.svg', './widget.html', './widget-ac.json'];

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
<p>Откройте приложение один раз с интернетом — оболочка, словарь и озвучка сохранятся автоматически, после чего оно будет работать без сети.</p>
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
        await Promise.all(keys.filter(k => !k.startsWith(VER) && !KEEP.has(k)).map(k => caches.delete(k)));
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
    if (data.type === 'WIDGET_AUTH') {
        event.waitUntil((async () => {
            const c = await caches.open(WAUTH);
            await c.put('./auth', new Response(JSON.stringify(data.auth || {}), { headers: { 'Content-Type': 'application/json' } }));
            await refreshWidget();
        })());
        return;
    }
    if (data.type === 'REFRESH_WIDGET') { event.waitUntil(refreshWidget()); return; }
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

async function readWidgetAuth() {
    try { const c = await caches.open(WAUTH); const r = await c.match('./auth'); return r ? await r.json() : null; }
    catch (e) { return null; }
}
async function refreshWidget() {
    const auth = await readWidgetAuth();
    if (!auth || !auth.uid) return;
    try {
        const res = await fetch(`${auth.api}/api/widget?user_id=${auth.uid}`, { headers: auth.headers || {} });
        if (!res.ok) return;
        const data = await res.json();
        const c = await caches.open(WIDGET);
        await c.put('./last', new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } }));
        try { if (self.widgets && self.widgets.updateByTag) await self.widgets.updateByTag('sunday-daily', { data }); } catch (e) {}
        await broadcast({ type: 'WIDGET_DATA', data });
    } catch (e) {}
}
self.addEventListener('periodicsync', e => { if (e.tag === 'sunday-widget') e.waitUntil(refreshWidget()); });
self.addEventListener('sync', e => { if (e.tag === 'sunday-widget') e.waitUntil(refreshWidget()); });
try {
    self.addEventListener('widgetinstall', e => e.waitUntil(refreshWidget()));
    self.addEventListener('widgetresume', e => e.waitUntil(refreshWidget()));
    self.addEventListener('widgetupdate', e => e.waitUntil(refreshWidget()));
} catch (e) {}

self.addEventListener('fetch', event => {
    const req = event.request;
    if (req.method !== 'GET') return;
    const url = new URL(req.url);

    if (req.mode === 'navigate') {
        event.respondWith((async () => {
            const cache = await caches.open(STATIC);
            // Кэшируем под ключом оболочки ТОЛЬКО саму оболочку,
            // иначе reset.html или любая другая HTML-страница затрёт её.
            const isShell = url.pathname.endsWith('/') || url.pathname.endsWith('/index.html');
            const isWidget = url.pathname.endsWith('/widget.html');
            try {
                const res = await fetch(req, { redirect: 'follow', cache: 'no-cache' });
                const ct = (res && res.headers.get('content-type')) || '';
                if (res && res.ok && ct.includes('text/html')) {
                    if (isShell) await cache.put('./index.html', res.clone());
                    else if (isWidget) await cache.put('./widget.html', res.clone());
                    return res;
                }
            } catch (e) { /* офлайн — уходим в кэш */ }
            if (isShell) {
                const hit = await cache.match('./index.html') || await cache.match('./');
                if (hit) return hit;
            }
            if (isWidget) {
                const hit = await cache.match('./widget.html');
                if (hit) return hit;
            }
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

    if (url.pathname.includes('/api/widget')) {
        event.respondWith((async () => {
            const cache = await caches.open(WIDGET);
            try {
                const res = await fetch(req);
                if (res && res.ok) { await cache.put('./last', res.clone()); return res; }
                throw new Error('bad');
            } catch (e) {
                const hit = await cache.match('./last');
                if (hit) return hit;
                return new Response(JSON.stringify({ offline: true }), { status: 503, headers: { 'Content-Type': 'application/json' } });
            }
        })());
        return;
    }

    if (url.pathname.includes('/api/dictation')) return;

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
                // Кэшируем только успешный или opaque-ответ, never 404/5xx
                if (res && (res.ok || res.type === 'opaque')) await cache.put(req, res.clone());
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
            if (hit) {
                // Держим SW живым, пока фоновое обновление не завершится
                event.waitUntil(network);
                return hit;
            }
            const res = await network;
            return res || new Response('', { status: 504 });
        })());
    }
});
