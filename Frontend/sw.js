const VER = 'sunday-v1';
const STATIC = VER + '-static';
const AUDIO = VER + '-audio';
const DATA = VER + '-data';
const CORE = ['./', './index.html', './manifest.json', './icon.svg'];

self.addEventListener('install', event => {
    event.waitUntil((async () => {
        const cache = await caches.open(STATIC);
        await Promise.allSettled(CORE.map(u => cache.add(u)));
        await self.skipWaiting();
    })());
});

self.addEventListener('activate', event => {
    event.waitUntil((async () => {
        const keys = await caches.keys();
        await Promise.all(keys.filter(k => !k.startsWith(VER)).map(k => caches.delete(k)));
        await self.clients.claim();
    })());
});

async function trim(name, max) {
    const cache = await caches.open(name);
    const keys = await cache.keys();
    if (keys.length > max) await cache.delete(keys[0]);
}

self.addEventListener('fetch', event => {
    const req = event.request;
    if (req.method !== 'GET') return;
    const url = new URL(req.url);

    // Озвучка — cache-first, работает офлайн
    if (url.pathname.includes('/api/tts')) {
        event.respondWith((async () => {
            const cache = await caches.open(AUDIO);
            const hit = await cache.match(req);
            if (hit) return hit;
            try {
                const res = await fetch(req);
                if (res && (res.ok || res.type === 'opaque')) {
                    await cache.put(req, res.clone());
                    await trim(AUDIO, 150);
                }
                return res;
            } catch (e) {
                return new Response('', { status: 504 });
            }
        })());
        return;
    }

    // Остальные API — network-first, кэш как fallback
    if (url.pathname.includes('/api/')) {
        event.respondWith((async () => {
            const cache = await caches.open(DATA);
            try {
                const res = await fetch(req);
                if (res && res.ok) {
                    await cache.put(req, res.clone());
                    await trim(DATA, 40);
                }
                return res;
            } catch (e) {
                const hit = await cache.match(req);
                return hit || new Response(JSON.stringify({ error: 'offline' }), {
                    status: 503, headers: { 'Content-Type': 'application/json' }
                });
            }
        })());
        return;
    }

    // Telegram SDK — cache-first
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

    // Оболочка приложения — stale-while-revalidate
    if (url.origin === self.location.origin) {
        event.respondWith((async () => {
            const cache = await caches.open(STATIC);
            const hit = await cache.match(req, { ignoreSearch: true });
            const network = fetch(req).then(async res => {
                if (res && res.ok) await cache.put(req, res.clone());
                return res;
            }).catch(() => null);
            if (hit) return hit;
            const res = await network;
            if (res) return res;
            if (req.mode === 'navigate') {
                const shell = await cache.match('./index.html');
                if (shell) return shell;
            }
            return new Response('Offline', { status: 504 });
        })());
    }
});
