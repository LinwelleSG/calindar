const SHELL_CACHE = 'calindar-shell-v12';
const RUNTIME_CACHE = 'calindar-runtime-v12';

const PRECACHE_URLS = [
    '/',
    '/manifest.json',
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

    if (url.origin === self.location.origin) {
        // Never intercept dynamic API or Socket.IO endpoints
        if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/socket.io/')) {
            return;
        }

        // Network-first for HTML navigations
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

        // Network-first for JS, CSS, and manifest so mobile devices never run stale scripts
        if (
            url.pathname.endsWith('.js') ||
            url.pathname.endsWith('.css') ||
            url.pathname === '/manifest.json'
        ) {
            event.respondWith(networkFirstAsset(SHELL_CACHE, req));
            return;
        }

        // Stale-while-revalidate for icons and images
        if (url.pathname.startsWith('/static/') || url.pathname === '/favicon.ico') {
            event.respondWith(staleWhileRevalidate(SHELL_CACHE, req));
            return;
        }
    }

    if (ALLOWED_CDN_HOSTS.has(url.hostname)) {
        event.respondWith(staleWhileRevalidate(RUNTIME_CACHE, req));
    }
});

async function networkFirstAsset(cacheName, request) {
    const cache = await caches.open(cacheName);
    try {
        const networkRes = await fetch(request);
        if (networkRes && networkRes.status === 200) {
            cache.put(request, networkRes.clone());
        }
        return networkRes;
    } catch {
        const cached = await cache.match(request, { ignoreSearch: false });
        return cached || new Response('Offline', { status: 503 });
    }
}

async function staleWhileRevalidate(cacheName, request) {
    const cache = await caches.open(cacheName);
    const cached = await cache.match(request, { ignoreSearch: false });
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

function showResilientNotification(title, options) {
    return self.registration.showNotification(title, options).catch(() =>
        self.registration.showNotification(title, {
            body: options.body || '',
            icon: '/static/icons/icon-192x192.png',
            tag: options.tag || 'calindar-reminder',
            data: options.data || { url: '/' },
        })
    );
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
    const safeTag = payload.tag || 'calindar-reminder';
    const options = {
        body: payload.body || 'You have an upcoming shared reminder.',
        icon: '/static/icons/icon-192x192.png',
        badge: '/static/icons/icon-192x192.png',
        tag: safeTag,
        renotify: true,
        requireInteraction: true,
        vibrate: [240, 100, 240, 100, 280],
        data: {
            url: payload.url || '/',
            dispatch_key: payload.dispatch_key || '',
            event_id: payload.event_id || null,
            note_id: payload.note_id || null,
        },
    };

    event.waitUntil(
        Promise.all([
            showResilientNotification(title, options),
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

// Auto-heal rotated FCM / APNs push tokens in the background
self.addEventListener('pushsubscriptionchange', (event) => {
    event.waitUntil(
        (async () => {
            try {
                const keyRes = await fetch('/api/push/vapid-public-key', { credentials: 'same-origin' });
                const keyJson = await keyRes.json();
                const pubKey = keyJson && keyJson.public_key;
                if (!pubKey) return;

                const padding = '='.repeat((4 - (pubKey.length % 4)) % 4);
                const base64 = (pubKey + padding).replace(/-/g, '+').replace(/_/g, '/');
                const raw = atob(base64);
                const appServerKey = new Uint8Array(raw.length);
                for (let i = 0; i < raw.length; ++i) appServerKey[i] = raw.charCodeAt(i);

                const newSub = await self.registration.pushManager.subscribe({
                    userVisibleOnly: true,
                    applicationServerKey: appServerKey,
                });
                await fetch('/api/push/subscribe', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-Requested-With': 'CalindarPWA',
                    },
                    body: JSON.stringify({ subscription: newSub.toJSON() }),
                });
            } catch {
                // ignore background renewal race
            }
        })()
    );
});

self.addEventListener('message', (event) => {
    const data = event.data || {};
    if (data.type === 'SKIP_WAITING') {
        self.skipWaiting();
    } else if (data.type === 'SHOW_NOTIFICATION' && data.title) {
        event.waitUntil(
            showResilientNotification(data.title, {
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
