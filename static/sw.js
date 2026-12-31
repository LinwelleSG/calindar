const SHELL_CACHE = 'calindar-shell-v18';
const RUNTIME_CACHE = 'calindar-runtime-v18';
const ALARM_STATE_CACHE = 'calindar-alarm-state-v1';
const ACTIVE_ALARM_URL = '/calindar-active-alarm.json';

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

async function saveActiveAlarmSnapshot(alarmPayload) {
    try {
        const cache = await caches.open(ALARM_STATE_CACHE);
        const body = JSON.stringify({
            active: true,
            saved_at: Date.now(),
            ...alarmPayload,
        });
        await cache.put(
            ACTIVE_ALARM_URL,
            new Response(body, {
                status: 200,
                headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' },
            })
        );
    } catch {
        // ignore storage errors
    }
}

async function clearActiveAlarmSnapshot() {
    try {
        const cache = await caches.open(ALARM_STATE_CACHE);
        await cache.delete(ACTIVE_ALARM_URL);
    } catch {
        // ignore
    }
}

async function closeMatchingNotifications(tagOrAlarmKey) {
    try {
        if (!self.registration.getNotifications) return;
        const list = await self.registration.getNotifications();
        for (const n of list) {
            const d = n.data || {};
            if (
                !tagOrAlarmKey ||
                n.tag === tagOrAlarmKey ||
                n.tag === `calindar-${tagOrAlarmKey}` ||
                n.tag.startsWith(`calindar-${tagOrAlarmKey}-b`) ||
                d.alarm_key === tagOrAlarmKey ||
                d.dispatch_key === tagOrAlarmKey
            ) {
                n.close();
            }
        }
    } catch {
        // ignore
    }
}

self.addEventListener('install', (event) => {
    event.waitUntil(
        caches.open(SHELL_CACHE)
            .then((cache) => cache.addAll(PRECACHE_URLS))
            .then(() => self.skipWaiting())
    );
});

self.addEventListener('activate', (event) => {
    const keep = new Set([SHELL_CACHE, RUNTIME_CACHE, ALARM_STATE_CACHE]);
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
        // Serve ephemeral active ringing alarm snapshot to cold-booted / resumed PWA windows
        if (url.pathname === ACTIVE_ALARM_URL) {
            event.respondWith(
                (async () => {
                    try {
                        const cache = await caches.open(ALARM_STATE_CACHE);
                        const hit = await cache.match(ACTIVE_ALARM_URL);
                        if (hit) {
                            const data = await hit.json();
                            if (data && data.active && (Date.now() - (data.saved_at || 0)) < 30 * 60000) {
                                return new Response(JSON.stringify(data), {
                                    status: 200,
                                    headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' },
                                });
                            }
                            await cache.delete(ACTIVE_ALARM_URL);
                        }
                    } catch {
                        // ignore
                    }
                    return new Response(JSON.stringify({ active: false }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' },
                    });
                })()
            );
            return;
        }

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
            renotify: true,
            requireInteraction: true,
            data: options.data || { url: '/' },
        })
    );
}

// Background & Lock-Screen Encrypted Web Push Delivery (Standard + Persistent Alarm Mode)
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

    const isAlarm = Boolean(payload.alarm_mode);
    const title = payload.title || (isAlarm ? '⏰ Calindar Alarm' : '🔔 Calindar Reminder');
    const alarmKey = payload.alarm_key || payload.dispatch_key || '';
    const burstIdx = payload.burst_index || 1;
    const safeTag = payload.tag || (
        isAlarm && alarmKey
            ? `calindar-${alarmKey}-b${burstIdx}`
            : (alarmKey ? `calindar-${alarmKey}` : 'calindar-reminder')
    );

    const notifData = {
        url: payload.url || (isAlarm ? '/?alarm_ring=1' : '/'),
        title,
        event_title: payload.event_title || '',
        body: payload.body || 'You have an upcoming shared reminder.',
        tag: safeTag,
        dispatch_key: payload.dispatch_key || '',
        alarm_key: alarmKey,
        ack_token: payload.ack_token || '',
        alarm_mode: isAlarm,
        burst_index: burstIdx,
        total_bursts: payload.total_bursts || 1,
        event_id: payload.event_id || null,
        note_id: payload.note_id || null,
        kind: payload.kind || '',
    };

    const options = {
        body: notifData.body,
        icon: '/static/icons/icon-192x192.png',
        badge: '/static/icons/icon-192x192.png',
        tag: safeTag,
        silent: false,
        renotify: true,
        requireInteraction: true,
        vibrate: isAlarm
            ? [650, 160, 650, 160, 650, 160, 850, 200, 850]
            : [280, 100, 280, 100, 320],
        data: notifData,
    };

    if (isAlarm) {
        options.actions = [
            { action: 'stop_alarm', title: '🛑 Stop Alarm' },
            { action: 'snooze_10', title: '💤 Snooze 10m' },
        ];
    }

    const tasks = [
        showResilientNotification(title, options),
        self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clients) => {
            for (const client of clients) {
                client.postMessage({
                    type: 'PUSH_RECEIVED',
                    payload: { ...payload, ...notifData },
                });
            }
        }),
    ];

    if (isAlarm) {
        tasks.unshift(saveActiveAlarmSnapshot(notifData));
    }

    event.waitUntil(Promise.all(tasks));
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
    } else if (data.type === 'CLEAR_ALARM_STATE') {
        event.waitUntil(
            Promise.all([
                clearActiveAlarmSnapshot(),
                closeMatchingNotifications(data.alarm_key || data.tag || ''),
            ])
        );
    } else if (data.type === 'SHOW_NOTIFICATION' && data.title) {
        const isAlarm = Boolean(data.alarm_mode);
        const notifOpts = {
            body: data.body || '',
            icon: '/static/icons/icon-192x192.png',
            badge: '/static/icons/icon-192x192.png',
            vibrate: isAlarm ? [520, 160, 520, 160, 700] : [220, 100, 220],
            renotify: true,
            requireInteraction: true,
            tag: data.tag || 'calindar-reminder',
            data: {
                url: isAlarm ? '/?alarm_ring=1' : '/',
                alarm_mode: isAlarm,
                alarm_key: data.alarm_key || '',
                dispatch_key: data.dispatch_key || '',
                title: data.title,
                event_title: data.event_title || data.title,
                body: data.body || '',
                event_id: data.event_id || null,
            },
        };
        if (isAlarm) {
            notifOpts.actions = [
                { action: 'stop_alarm', title: '🛑 Stop Alarm' },
                { action: 'snooze_10', title: '💤 Snooze 10m' },
            ];
        }
        event.waitUntil(showResilientNotification(data.title, notifOpts));
    }
});

self.addEventListener('notificationclick', (event) => {
    const action = event.action || '';
    const d = event.notification.data || {};
    const alarmKey = d.alarm_key || d.dispatch_key || '';
    const ackToken = d.ack_token || '';
    event.notification.close();

    const getDeviceEndpoint = async () => {
        try {
            const sub = await self.registration.pushManager?.getSubscription();
            return sub ? sub.endpoint : '';
        } catch {
            return '';
        }
    };

    // 1. Direct lock-screen "Stop Alarm" button tap -> silence server bursts & open tabs without 401s
    if (action === 'stop_alarm') {
        event.waitUntil(
            (async () => {
                await clearActiveAlarmSnapshot();
                await closeMatchingNotifications(alarmKey || event.notification.tag);
                if (alarmKey) {
                    const endpoint = await getDeviceEndpoint();
                    await fetch('/api/push/alarm-ack', {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: {
                            'Content-Type': 'application/json',
                            'X-Requested-With': 'CalindarPWA',
                        },
                        body: JSON.stringify({
                            alarm_key: alarmKey,
                            ack_token: ackToken,
                            endpoint,
                        }),
                    }).catch(() => {});
                }
                const clients = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
                for (const c of clients) {
                    c.postMessage({ type: 'ALARM_STOPPED_FROM_SW', alarm_key: alarmKey });
                }
            })()
        );
        return;
    }

    // 2. Direct lock-screen "Snooze 10m" button tap -> arm server snooze push without 401s
    if (action === 'snooze_10') {
        event.waitUntil(
            (async () => {
                await clearActiveAlarmSnapshot();
                await closeMatchingNotifications(alarmKey || event.notification.tag);
                const endpoint = await getDeviceEndpoint();
                await fetch('/api/push/alarm-snooze', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-Requested-With': 'CalindarPWA',
                    },
                    body: JSON.stringify({
                        alarm_key: alarmKey,
                        ack_token: ackToken,
                        endpoint,
                        snooze_minutes: 10,
                        title: d.event_title || d.title || 'Calindar Alarm',
                        body: d.body || '',
                        event_id: d.event_id || null,
                    }),
                }).catch(() => {});
                const clients = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
                for (const c of clients) {
                    c.postMessage({
                        type: 'ALARM_SNOOZED_FROM_SW',
                        alarm_key: alarmKey,
                        snooze_minutes: 10,
                    });
                }
            })()
        );
        return;
    }

    // 3. Tapping the notification body -> focus or open Calindar (and trigger full-screen ringing alarm modal!)
    const targetUrl = d.alarm_mode ? '/?alarm_ring=1' : (d.url || '/');
    event.waitUntil(
        (async () => {
            const clientList = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
            for (const client of clientList) {
                if (d.alarm_mode) {
                    client.postMessage({ type: 'OPEN_RINGING_ALARM', payload: d });
                }
                if ('focus' in client) {
                    return client.focus();
                }
            }
            if (self.clients.openWindow) {
                return self.clients.openWindow(targetUrl);
            }
        })()
    );
});
