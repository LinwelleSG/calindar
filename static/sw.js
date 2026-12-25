const SHELL_CACHE = 'calindar-shell-v7';
const RUNTIME_CACHE = 'calindar-runtime-v7';

const PRECACHE_URLS = [
    '/',
    '/manifest.json',
    '/static/css/style.css',
    '/static/js/app.js',
    '/static/icons/icon-192x192.png',
    '/static/icons/icon-512x512.png',
    '/static/icons/icon-maskable-192x192.png',
    '/static/icons/icon-maskable-512x512.png',
    '/static/icons/apple-touch-icon.png',
    '/static/icons/favicon-32x32.png',
];

const ALLOWED_CDN_HOSTS = new Set([
    'cdnjs.cloudflare.com',
    'fonts.googleapis.com',
    'fonts.gstatic.com',
]);

self.addEventListener('install', (event) => {
    event.waitUntil(
        caches.open(SHELL_CACHE)
            .then((cache) => cache.addAll(PRECACHE_URLS))
            .then(() => self.skipWaiting())
    );
});

self.addEventListener('activate', (event) => {
    const keep = new Set([SHELL_CACHE, RUNTIME_CACHE]);
    event.waitUntil(
        caches.keys()
            .then((keys) => Promise.all(
                keys.filter((k) => !keep.has(k)).map((k) => caches.delete(k))
            ))
            .then(() => self.clients.claim())
    );
});

self.addEventListener('fetch', (event) => {
    const req = event.request;
    if (req.method !== 'GET') return;

    const url = new URL(req.url);

    // Never intercept dynamic API or Socket.IO endpoints
    if (url.origin === self.location.origin) {
        if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/socket.io/')) {
            return;
        }

        // Network-first for HTML navigations; update shell cache and fall back offline
        if (req.mode === 'navigate' || url.pathname === '/') {
            event.respondWith(
                fetch(req)
                    .then((res) => {
                        if (res && res.ok) {
                            const copy = res.clone();
                            caches.open(SHELL_CACHE).then((c) => c.put('/', copy));
                        }
                        return res;
                    })
                    .catch(async () => {
                        const cached = await caches.match('/');
                        return cached || new Response('Offline', { status: 503 });
                    })
            );
            return;
        }

        // Stale-while-revalidate for local static assets & manifest
        if (url.pathname.startsWith('/static/') || url.pathname === '/manifest.json' || url.pathname === '/favicon.ico') {
            event.respondWith(staleWhileRevalidate(SHELL_CACHE, req));
            return;
        }
    }

    // Cache fonts, icons, and Socket.IO client from trusted CDNs for offline mobile use
    if (ALLOWED_CDN_HOSTS.has(url.hostname)) {
        event.respondWith(staleWhileRevalidate(RUNTIME_CACHE, req));
    }
});

async function staleWhileRevalidate(cacheName, request) {
    const cache = await caches.open(cacheName);
    const cached = await cache.match(request, { ignoreSearch: false }) || await cache.match(request, { ignoreSearch: true });
    const fetchPromise = fetch(request)
        .then((networkRes) => {
            if (networkRes && (networkRes.status === 200 || networkRes.type === 'opaque')) {
                cache.put(request, networkRes.clone());
            }
            return networkRes;
        })
        .catch(() => cached);
    return cached || fetchPromise;
}

// Background & Lock-Screen Encrypted Web Push Delivery
self.addEventListener('push', (event) => {
    let payload = {};
    if (event.data) {
        try {
            payload = event.data.json();
        } catch {
            payload = {
                title: '🔔 Calindar Reminder',
                body: event.data.text(),
            };
        }
    }

    const title = payload.title || '🔔 Calindar Reminder';
    const options = {
        body: payload.body || 'You have an upcoming shared reminder.',
        icon: '/static/icons/icon-192x192.png',
        badge: '/static/icons/icon-192x192.png',
        tag: payload.tag || 'calindar-reminder',
        renotify: true,
        requireInteraction: true,
        vibrate: [220, 100, 220, 100, 260],
        data: {
            url: payload.url || '/',
            dispatch_key: payload.dispatch_key || '',
            event_id: payload.event_id || null,
            note_id: payload.note_id || null,
        },
    };

    event.waitUntil(
        Promise.all([
            self.registration.showNotification(title, options),
            self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clients) => {
                for (const client of clients) {
                    client.postMessage({
                        type: 'PUSH_RECEIVED',
                        payload,
                    });
                }
            }),
        ])
    );
});

self.addEventListener('message', (event) => {
    const data = event.data || {};
    if (data.type === 'SKIP_WAITING') {
        self.skipWaiting();
    } else if (data.type === 'SHOW_NOTIFICATION' && data.title) {
        event.waitUntil(
            self.registration.showNotification(data.title, {
                body: data.body || '',
                icon: '/static/icons/icon-192x192.png',
                badge: '/static/icons/icon-192x192.png',
                vibrate: [220, 100, 220],
                renotify: true,
                requireInteraction: true,
                tag: data.tag || 'calindar-reminder',
                data: { url: '/' },
            })
        );
    }
});

self.addEventListener('notificationclick', (event) => {
    event.notification.close();
    const targetUrl = (event.notification.data && event.notification.data.url) || '/';
    event.waitUntil(
        self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientList) => {
            for (const client of clientList) {
                if ('focus' in client) return client.focus();
            }
            if (self.clients.openWindow) return self.clients.openWindow(targetUrl);
        })
    );
});
