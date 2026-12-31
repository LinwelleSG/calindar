/* ==========================================================================
   Calindar 2.1 — Mobile, Tablet & Desktop PWA Client
   ========================================================================== */

(() => {
    'use strict';

    const CATEGORY_META = {
        together: { label: 'Together', icon: '💑' },
        reminder: { label: 'Reminder', icon: '🔔' },
        celebration: { label: 'Celebration', icon: '🎉' },
        schedule: { label: 'Schedule', icon: '🗓️' },
        home: { label: 'Home', icon: '🏡' },
    };

    const MONTH_NAMES = [
        'January', 'February', 'March', 'April', 'May', 'June',
        'July', 'August', 'September', 'October', 'November', 'December',
    ];
    const SHORT_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    const SHORT_DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

    // =========================================================================
    // Date & Recurrence Utilities
    // =========================================================================

    function pad2(n) {
        return String(n).padStart(2, '0');
    }

    function toDateInputValue(d) {
        return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
    }

    function toTimeInputValue(d) {
        return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
    }

    function toDateTimeLocalValue(d) {
        return `${toDateInputValue(d)}T${toTimeInputValue(d)}`;
    }

    function parseLocalISO(str) {
        if (!str) return null;
        const clean = str.endsWith('Z') ? str.slice(0, -1) : str;
        return new Date(clean);
    }

    function startOfDay(d) {
        return new Date(d.getFullYear(), d.getMonth(), d.getDate(), 0, 0, 0, 0);
    }

    function endOfDay(d) {
        return new Date(d.getFullYear(), d.getMonth(), d.getDate(), 23, 59, 59, 999);
    }

    function isSameDay(a, b) {
        return (
            a.getFullYear() === b.getFullYear() &&
            a.getMonth() === b.getMonth() &&
            a.getDate() === b.getDate()
        );
    }

    function addMonthsClamped(baseDate, monthsToAdd) {
        const targetMonthIndex = baseDate.getMonth() + monthsToAdd;
        const targetYear = baseDate.getFullYear() + Math.floor(targetMonthIndex / 12);
        const normMonth = ((targetMonthIndex % 12) + 12) % 12;
        const maxDay = new Date(targetYear, normMonth + 1, 0).getDate();
        const clampedDay = Math.min(baseDate.getDate(), maxDay);
        return new Date(
            targetYear,
            normMonth,
            clampedDay,
            baseDate.getHours(),
            baseDate.getMinutes(),
            baseDate.getSeconds(),
            0
        );
    }

    function expandEventsForRange(baseEvents, rangeStart, rangeEnd) {
        const occurrences = [];
        const rStartMs = rangeStart.getTime();
        const rEndMs = rangeEnd.getTime();

        for (const ev of baseEvents) {
            const baseStart = parseLocalISO(ev.start_time);
            const baseEnd = parseLocalISO(ev.end_time);
            if (!baseStart || !baseEnd || isNaN(baseStart.getTime())) continue;

            const durationMs = Math.max(0, baseEnd.getTime() - baseStart.getTime());
            const rec = ev.recurrence || 'none';
            const untilDate = ev.recurrence_until ? parseLocalISO(ev.recurrence_until) : null;
            const hardEndMs = untilDate ? Math.min(rEndMs, untilDate.getTime()) : rEndMs;

            if (rec === 'none') {
                if (baseEnd.getTime() >= rStartMs && baseStart.getTime() <= rEndMs) {
                    occurrences.push({
                        ...ev,
                        occurrenceStart: baseStart,
                        occurrenceEnd: baseEnd,
                        occurrenceKey: `${ev.id}_${baseStart.getTime()}`,
                    });
                }
                continue;
            }

            let step = 0;
            const MAX_ITER = 800;
            while (step < MAX_ITER) {
                let occStart;
                if (rec === 'daily') {
                    occStart = new Date(baseStart.getTime());
                    occStart.setDate(baseStart.getDate() + step);
                } else if (rec === 'weekly') {
                    occStart = new Date(baseStart.getTime());
                    occStart.setDate(baseStart.getDate() + step * 7);
                } else if (rec === 'monthly') {
                    occStart = addMonthsClamped(baseStart, step);
                } else if (rec === 'yearly') {
                    occStart = addMonthsClamped(baseStart, step * 12);
                } else {
                    break;
                }

                const occStartMs = occStart.getTime();
                if (occStartMs > hardEndMs) break;

                const occEnd = new Date(occStartMs + durationMs);
                if (occEnd.getTime() >= rStartMs) {
                    occurrences.push({
                        ...ev,
                        occurrenceStart: occStart,
                        occurrenceEnd: occEnd,
                        occurrenceKey: `${ev.id}_${occStartMs}`,
                    });
                }
                step += 1;
            }
        }

        occurrences.sort((a, b) => a.occurrenceStart - b.occurrenceStart);
        return occurrences;
    }

    function occurrenceOverlapsDay(occ, dayDate) {
        const dStart = startOfDay(dayDate).getTime();
        const dEnd = endOfDay(dayDate).getTime();
        return occ.occurrenceEnd.getTime() >= dStart && occ.occurrenceStart.getTime() <= dEnd;
    }

    function formatShortTime(d) {
        const h = d.getHours();
        const m = d.getMinutes();
        const ampm = h >= 12 ? 'PM' : 'AM';
        const h12 = h % 12 || 12;
        return m === 0 ? `${h12} ${ampm}` : `${h12}:${pad2(m)} ${ampm}`;
    }

    function formatReadableTime(d) {
        return d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    }

    function formatEventTimeSpan(occ) {
        if (occ.all_day) return 'All day';
        if (isSameDay(occ.occurrenceStart, occ.occurrenceEnd)) {
            return `${formatReadableTime(occ.occurrenceStart)} – ${formatReadableTime(occ.occurrenceEnd)}`;
        }
        return `${SHORT_MONTHS[occ.occurrenceStart.getMonth()]} ${occ.occurrenceStart.getDate()}, ${formatReadableTime(occ.occurrenceStart)} – ${SHORT_MONTHS[occ.occurrenceEnd.getMonth()]} ${occ.occurrenceEnd.getDate()}, ${formatReadableTime(occ.occurrenceEnd)}`;
    }

    function escapeHtml(str) {
        const div = document.createElement('div');
        div.textContent = str ?? '';
        return div.innerHTML;
    }

    function initialsOf(name) {
        if (!name) return '?';
        const parts = name.trim().split(/\s+/);
        if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
        return name.slice(0, 2).toUpperCase();
    }

    function formatDispatchStamp(d) {
        return `${d.getFullYear()}${pad2(d.getMonth() + 1)}${pad2(d.getDate())}T${pad2(d.getHours())}${pad2(d.getMinutes())}`;
    }

    function makeEventDispatchKey(eventId, occStart, reminderMinutes) {
        return `ev-${eventId}-${formatDispatchStamp(occStart)}-${reminderMinutes}`;
    }

    function makeNoteDispatchKey(noteId, dueDate) {
        return `note-${noteId}-${formatDispatchStamp(dueDate)}`;
    }

    function urlBase64ToUint8Array(base64String) {
        const padding = '='.repeat((4 - (base64String.length % 4)) % 4);
        const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/');
        const rawData = window.atob(base64);
        const outputArray = new Uint8Array(rawData.length);
        for (let i = 0; i < rawData.length; ++i) {
            outputArray[i] = rawData.charCodeAt(i);
        }
        return outputArray;
    }

    function createAlarmWavBlobUrl(loud = true) {
        const sampleRate = 22050;
        const durationSec = loud ? 1.6 : 2.0;
        const numSamples = Math.floor(sampleRate * durationSec);
        const buffer = new ArrayBuffer(44 + numSamples * 2);
        const view = new DataView(buffer);

        const writeAscii = (offset, str) => {
            for (let i = 0; i < str.length; i++) {
                view.setUint8(offset + i, str.charCodeAt(i));
            }
        };

        writeAscii(0, 'RIFF');
        view.setUint32(4, 36 + numSamples * 2, true);
        writeAscii(8, 'WAVE');
        writeAscii(12, 'fmt ');
        view.setUint32(16, 16, true);
        view.setUint16(20, 1, true); // PCM
        view.setUint16(22, 1, true); // Mono
        view.setUint32(24, sampleRate, true);
        view.setUint32(28, sampleRate * 2, true);
        view.setUint16(32, 2, true);
        view.setUint16(34, 16, true);
        writeAscii(36, 'data');
        view.setUint32(40, numSamples * 2, true);

        const pulses = [
            { s: 0.00, e: 0.135, f: 880.0 },
            { s: 0.165, e: 0.30, f: 1174.66 },
            { s: 0.33, e: 0.465, f: 880.0 },
            { s: 0.495, e: 0.65, f: 1174.66 },
        ];

        for (let i = 0; i < numSamples; i++) {
            const t = i / sampleRate;
            let sample = 0;
            if (loud) {
                for (let pIdx = 0; pIdx < pulses.length; pIdx++) {
                    const p = pulses[pIdx];
                    if (t >= p.s && t <= p.e) {
                        const localT = t - p.s;
                        const len = p.e - p.s;
                        const env = Math.min(1, localT / 0.006, (len - localT) / 0.008);
                        const w = 2 * Math.PI * p.f * localT;
                        // Rich multi-harmonic alarm clock waveform (projects loudly on tiny phone speakers & bypasses iOS mute switch via <audio>)
                        const raw = (
                            0.56 * Math.sin(w) +
                            0.28 * Math.sin(2 * w) +
                            0.16 * Math.sin(3 * w)
                        );
                        sample = Math.max(-1, Math.min(1, raw * env * 0.94));
                        break;
                    }
                }
            } else {
                // Sub-audible non-zero keep-alive PCM (-80 dBFS) so iOS/Android keep hardware audio clock active while screen is locked
                sample = Math.sin(2 * Math.PI * 24 * t) * 0.00012;
            }
            view.setInt16(44 + i * 2, Math.round(sample * 32767), true);
        }

        return URL.createObjectURL(new Blob([buffer], { type: 'audio/wav' }));
    }

    // =========================================================================
    // Main Application Class
    // =========================================================================

    class CalindarApp {
        constructor() {
            this.user = null;
            this.calendars = [];
            this.events = [];
            this.notes = [];
            this.presenceByCal = {};

            this.activeCalendarId = 'all';
            this.viewMode = 'month';
            this.viewDate = new Date();
            this.selectedDate = new Date();
            this.categoryFilter = 'all';
            this.searchQuery = '';

            this.socket = null;
            this.pollSyncTimer = null;
            this.realtimeMode = document.body?.dataset?.realtime || 'socketio';
            this.reminderTimer = null;
            this.exactReminderTimeout = null;
            this.confirmResolver = null;
            this.usernameCheckTimer = null;
            this.joinPreviewTimer = null;

            this.vapidPublicKey = document.body?.dataset?.vapidKey || '';
            this.pushSubscribedOnDevice = false;
            this.pushEndpoint = null;
            this.subscribedDevicesCount = 0;
            this.pushDevices = [];
            this.hasMobileDeviceSubscribed = false;
            this.lastPushError = '';
            this.knownEventIds = new Set();
            this.initializedKnownEvents = false;
            this.seenPartnerEventNotifs = new Set();

            this.deferredInstallPrompt = null;
            this.pendingShortcutAction = null;

            this.storedImportDocs = [];
            this.activeImportDoc = null;
            this.activePersonExtraction = null;
            this.selectedImportEntryKeys = new Set();
            this.importEntryTimeOverrides = {};
            this.legendEditsDirty = false;

            this.pendingLocks = new Set();
            this._tempIdCounter = -1;
            this.optimisticDeletedEventIds = new Set();
            this.optimisticDeletedNoteIds = new Set();

            // Persistent Phone Alarm Mode state (HTML5 WAV <audio> + Web Audio + MediaSession lock-screen bridge)
            this.sharedAudioCtx = null;
            this.loudAlarmWavUrl = createAlarmWavBlobUrl(true);
            this.standbyWavUrl = createAlarmWavBlobUrl(false);
            this.mediaAlarmEl = null;
            this.mediaAudioMode = 'idle'; // 'idle' | 'standby' | 'ringing'
            this.mediaUnlocked = false;
            this.scheduledClientAlarms = []; // [{ triggerMs, payload }]
            this.activeRingingAlarm = null;
            this.alarmBeepInterval = null;
            this.alarmVibrateInterval = null;
            this.alarmClockInterval = null;
            this.alarmAutoStopTimeout = null;
            this.localSnoozeTimeouts = new Map();
            this.alarmWakeLock = null;
            this.dismissedAlarmKeys = new Set();

            this.initTheme();
            this.initAudioUnlockWarmup();
            this.initServiceWorkerMessages();
            this.initPwaInstallAndConnectivity();
            this.captureUrlParams();
            this.bindUI();
            this.bootstrap();
        }

        // ---------------------------------------------------------------------
        // Theme, Status Bar Color & Notification Bell
        // ---------------------------------------------------------------------

        initTheme() {
            const saved = localStorage.getItem('calindar_theme');
            const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
            const theme = saved || (prefersDark ? 'dark' : 'light');
            this.applyTheme(theme);
        }

        applyTheme(theme) {
            document.documentElement.setAttribute('data-theme', theme);
            localStorage.setItem('calindar_theme', theme);
            const iconClass = theme === 'dark' ? 'fa-solid fa-sun' : 'fa-solid fa-moon';
            const btn1 = document.querySelector('#themeToggleBtn i');
            const btn2 = document.querySelector('#authThemeToggle i');
            if (btn1) btn1.className = iconClass;
            if (btn2) btn2.className = iconClass;

            const metaTheme = document.getElementById('metaThemeColor');
            if (metaTheme) {
                metaTheme.setAttribute('content', theme === 'dark' ? '#151210' : '#FAF7F2');
            }
        }

        toggleTheme() {
            const cur = document.documentElement.getAttribute('data-theme') || 'light';
            this.applyTheme(cur === 'dark' ? 'light' : 'dark');
        }

        isDevicePushActive() {
            const muted = localStorage.getItem('calindar_notif_muted') === '1';
            if (muted) return false;
            return Boolean(this.pushSubscribedOnDevice);
        }

        isMobileDeviceClient() {
            const ua = window.navigator.userAgent || '';
            return /Android|iPhone|iPad|iPod|Mobile/i.test(ua) || this.isIosDevice();
        }

        ensureMediaAlarmElement() {
            if (this.mediaAlarmEl) return this.mediaAlarmEl;
            const audio = document.createElement('audio');
            audio.setAttribute('playsinline', '');
            audio.setAttribute('webkit-playsinline', '');
            audio.preload = 'auto';
            audio.loop = true;
            audio.style.display = 'none';
            document.body.appendChild(audio);

            // Driven by hardware audio decoder clock — keeps firing 4x/sec EVEN WHILE PHONE SCREEN IS LOCKED!
            audio.addEventListener('timeupdate', () => {
                if (this.mediaAudioMode === 'standby' && this.user) {
                    this.checkScheduledClientAlarms();
                    this.checkDueReminders();
                }
            });
            this.mediaAlarmEl = audio;
            return audio;
        }

        unlockAudioOnUserGesture() {
            try {
                const Ctx = window.AudioContext || window.webkitAudioContext;
                if (Ctx) {
                    if (!this.sharedAudioCtx || this.sharedAudioCtx.state === 'closed') {
                        this.sharedAudioCtx = new Ctx();
                    }
                    if (this.sharedAudioCtx.state === 'suspended') {
                        this.sharedAudioCtx.resume().catch(() => {});
                    }
                    const buf = this.sharedAudioCtx.createBuffer(1, 1, 22050);
                    const src = this.sharedAudioCtx.createBufferSource();
                    src.buffer = buf;
                    src.connect(this.sharedAudioCtx.destination);
                    src.start(0);
                }
            } catch {
                // ignore
            }

            try {
                const audio = this.ensureMediaAlarmElement();
                if (!this.mediaUnlocked && this.mediaAudioMode === 'idle') {
                    audio.src = this.standbyWavUrl;
                    audio.volume = 0.01;
                    const p = audio.play();
                    if (p && typeof p.then === 'function') {
                        p.then(() => {
                            this.mediaUnlocked = true;
                            if (this.mediaAudioMode === 'idle' && !this.hasNearTermAlarmWithin(90 * 60000)) {
                                audio.pause();
                            } else if (this.mediaAudioMode === 'idle') {
                                this.mediaAudioMode = 'standby';
                            }
                        }).catch(() => {});
                    }
                } else if (this.activeRingingAlarm && this.mediaAudioMode === 'ringing' && audio.paused) {
                    audio.volume = 1.0;
                    audio.play().catch(() => {});
                }
            } catch {
                // ignore
            }

            if (this.activeRingingAlarm) {
                const hintBtn = document.getElementById('alarmTapAudioHint');
                if (hintBtn && (!this.mediaAlarmEl || !this.mediaAlarmEl.paused)) {
                    hintBtn.hidden = true;
                }
            }
        }

        initAudioUnlockWarmup() {
            const onGesture = () => {
                this.unlockAudioOnUserGesture();
                if (this.user && !this.activeRingingAlarm) {
                    this.syncLockedScreenAudioStandby();
                }
            };
            // Use click & touchend (trusted user-activation events for HTML5 <audio> & Web Audio on iOS Safari + Android Chrome)
            document.addEventListener('click', onGesture, { passive: true });
            document.addEventListener('touchend', onGesture, { passive: true });
            document.addEventListener('keydown', onGesture, { passive: true });
        }

        hasNearTermAlarmWithin(windowMs = 90 * 60000) {
            const nowMs = Date.now();
            for (const item of this.scheduledClientAlarms) {
                if (!this.dismissedAlarmKeys.has(item.payload.alarm_key) && item.triggerMs <= nowMs + windowMs && item.triggerMs >= nowMs - 60000) {
                    return true;
                }
            }
            if (!this.user || !Array.isArray(this.events)) return false;
            const fired = this.getFiredMap();
            const occs = expandEventsForRange(this.events, new Date(nowMs - 2 * 60000), new Date(nowMs + windowMs + 3600000));
            for (const occ of occs) {
                if (occ._optimistic || Number(occ.id) <= 0) continue;
                if (occ.alarm_mode === false) continue;
                const remMins = Number(occ.reminder_minutes);
                if (isNaN(remMins) || remMins < 0) continue;
                const dKey = makeEventDispatchKey(occ.id, occ.occurrenceStart, remMins);
                if (fired[dKey] || this.dismissedAlarmKeys.has(dKey)) continue;
                const trigMs = occ.occurrenceStart.getTime() - remMins * 60000;
                if (trigMs >= nowMs - 30000 && trigMs <= nowMs + windowMs) {
                    return true;
                }
            }
            return false;
        }

        syncLockedScreenAudioStandby() {
            if (this.activeRingingAlarm || this.mediaAudioMode === 'ringing') return;
            const audio = this.ensureMediaAlarmElement();
            if (this.hasNearTermAlarmWithin(90 * 60000)) {
                if (this.mediaAudioMode !== 'standby' || audio.paused) {
                    this.mediaAudioMode = 'standby';
                    if (!audio.src || audio.src !== this.standbyWavUrl) {
                        audio.src = this.standbyWavUrl;
                    }
                    audio.loop = true;
                    audio.volume = 0.01;
                    audio.play().then(() => {
                        this.mediaUnlocked = true;
                    }).catch(() => {
                        this.mediaAudioMode = 'idle';
                    });
                }
            } else if (this.mediaAudioMode === 'standby') {
                this.mediaAudioMode = 'idle';
                audio.pause();
            }
        }

        queueClientLockedScreenAlarm(triggerMs, alarmPayload) {
            const aKey = alarmPayload.alarm_key || alarmPayload.dispatch_key;
            this.scheduledClientAlarms = this.scheduledClientAlarms.filter(x => x.payload.alarm_key !== aKey);
            this.scheduledClientAlarms.push({ triggerMs, payload: alarmPayload });
            this.syncLockedScreenAudioStandby();
        }

        checkScheduledClientAlarms() {
            if (this.scheduledClientAlarms.length === 0) return;
            const nowMs = Date.now();
            const remaining = [];
            for (const item of this.scheduledClientAlarms) {
                const aKey = item.payload.alarm_key;
                if (this.dismissedAlarmKeys.has(aKey)) continue;
                if (nowMs >= item.triggerMs) {
                    this.triggerRingingAlarm(item.payload);
                } else {
                    remaining.push(item);
                }
            }
            this.scheduledClientAlarms = remaining;
        }

        initServiceWorkerMessages() {
            if (!('serviceWorker' in navigator)) return;
            navigator.serviceWorker.addEventListener('message', (event) => {
                const msg = event.data || {};
                if (msg.type === 'ALARM_STOPPED_FROM_SW') {
                    if (msg.alarm_key) this.dismissedAlarmKeys.add(msg.alarm_key);
                    this.stopAlarmRingingLoop();
                    return;
                }
                if (msg.type === 'ALARM_SNOOZED_FROM_SW') {
                    if (msg.alarm_key) this.dismissedAlarmKeys.add(msg.alarm_key);
                    this.stopAlarmRingingLoop();
                    this.toast(`💤 Alarm snoozed for ${msg.snooze_minutes || 10} minutes`, 'info');
                    return;
                }
                if (msg.type === 'OPEN_RINGING_ALARM' && msg.payload) {
                    const p = msg.payload;
                    const aKey = p.alarm_key || p.dispatch_key || '';
                    if (!aKey || !this.dismissedAlarmKeys.has(aKey)) {
                        this.triggerRingingAlarm(p);
                    }
                    return;
                }
                if (msg.type === 'PUSH_RECEIVED' && msg.payload) {
                    const p = msg.payload;
                    if (p.dispatch_key) {
                        this.markReminderFired(p.dispatch_key);
                    }
                    const kind = String(p.kind || '');
                    if (kind === 'partner_event_created' && p.event_id) {
                        const evId = Number(p.event_id);
                        this.seenPartnerEventNotifs.add(evId);
                        this.knownEventIds.add(evId);
                    }
                    if (kind.startsWith('partner_') && this.user && navigator.onLine) {
                        this.refreshAllData().catch(() => {});
                    }
                    if (p.alarm_mode) {
                        const aKey = p.alarm_key || p.dispatch_key || '';
                        if (!aKey || !this.dismissedAlarmKeys.has(aKey)) {
                            this.triggerRingingAlarm(p);
                        }
                        return;
                    }
                    this.toast(p.body || 'Reminder time reached', 'reminder', p.title || '🔔 Reminder', 9500);
                    this.playSoftChime();
                }
            });
        }

        async waitForActiveSwRegistration() {
            if (!('serviceWorker' in navigator)) return null;
            let reg = await navigator.serviceWorker.getRegistration('/');
            if (!reg) {
                reg = await navigator.serviceWorker.register('/sw.js', { scope: '/' });
            }
            if (reg.waiting) {
                reg.waiting.postMessage({ type: 'SKIP_WAITING' });
            }
            if (!reg.active) {
                const worker = reg.installing || reg.waiting;
                if (worker) {
                    await new Promise((resolve) => {
                        const timer = setTimeout(resolve, 5000);
                        worker.addEventListener('statechange', () => {
                            if (worker.state === 'activated' || worker.state === 'redundant') {
                                clearTimeout(timer);
                                resolve();
                            }
                        });
                    });
                }
                reg = (await navigator.serviceWorker.ready) || reg;
            }
            return (await navigator.serviceWorker.getRegistration('/')) || reg;
        }

        async ensureVapidKey() {
            if (this.vapidPublicKey) return this.vapidPublicKey;
            try {
                const res = await this.api('/api/push/vapid-public-key');
                this.vapidPublicKey = res?.public_key || '';
            } catch {
                this.vapidPublicKey = '';
            }
            return this.vapidPublicKey;
        }

        reportClientPushError(stage, err) {
            if (!this.user) return;
            this.api('/api/push/client-log', {
                method: 'POST',
                body: {
                    stage,
                    error_name: err?.name || 'Error',
                    error_message: err?.message || String(err || ''),
                    standalone: this.isStandaloneMode(),
                },
            }).catch(() => {});
        }

        async subscribePushManagerCleanly(reg, pubKey) {
            const desiredKey = urlBase64ToUint8Array(pubKey);
            let sub = await reg.pushManager.getSubscription();

            if (sub && sub.options && sub.options.applicationServerKey) {
                const existingKey = new Uint8Array(sub.options.applicationServerKey);
                let sameKey = existingKey.length === desiredKey.length;
                if (sameKey) {
                    for (let i = 0; i < desiredKey.length; i++) {
                        if (existingKey[i] !== desiredKey[i]) {
                            sameKey = false;
                            break;
                        }
                    }
                }
                if (!sameKey) {
                    await sub.unsubscribe().catch(() => {});
                    sub = null;
                }
            }

            if (!sub) {
                try {
                    sub = await reg.pushManager.subscribe({
                        userVisibleOnly: true,
                        applicationServerKey: desiredKey,
                    });
                } catch (err) {
                    // Retry once after clearing any corrupted/stale push registration
                    const stale = await reg.pushManager.getSubscription().catch(() => null);
                    if (stale) {
                        await stale.unsubscribe().catch(() => {});
                    }
                    sub = await reg.pushManager.subscribe({
                        userVisibleOnly: true,
                        applicationServerKey: desiredKey,
                    });
                    if (!sub) throw err;
                }
            }
            return sub;
        }

        applyServerPushDevices(res) {
            if (!res) return;
            if (typeof res.subscribed_devices === 'number') {
                this.subscribedDevicesCount = res.subscribed_devices;
            }
            if (Array.isArray(res.devices)) {
                this.pushDevices = res.devices;
            }
            if (typeof res.has_mobile_device === 'boolean') {
                this.hasMobileDeviceSubscribed = res.has_mobile_device;
            }
        }

        updateBellUI() {
            const active = this.isDevicePushActive();
            for (const id of ['notifToggleBtn', 'mobileBellBtn']) {
                const btn = document.getElementById(id);
                if (!btn) continue;
                btn.classList.toggle('active-bell', active);
                btn.innerHTML = active
                    ? '<i class="fa-solid fa-bell"></i>'
                    : '<i class="fa-regular fa-bell"></i>';
                btn.title = active
                    ? 'Lock-screen push alerts active on this device'
                    : 'Tap to enable phone & device reminder notifications';
            }
            this.updateEventAlarmDeviceNotice();
        }

        updateEventAlarmDeviceNotice() {
            const box = document.getElementById('eventAlarmDeviceNotice');
            if (!box) return;
            const remMins = Number(document.getElementById('eventReminderSelect')?.value ?? 15);
            if (remMins < 0) {
                box.hidden = true;
                return;
            }
            box.hidden = false;

            if (this.pushSubscribedOnDevice && localStorage.getItem('calindar_notif_muted') !== '1') {
                box.className = 'alarm-device-notice ok';
                box.innerHTML = `<span><i class="fa-solid fa-circle-check"></i> This device is linked — lock-screen push &amp; loud speaker alarm ready.</span>`;
                return;
            }

            if (this.isIosDevice() && !this.isStandaloneMode()) {
                box.className = 'alarm-device-notice warn';
                box.innerHTML = `
                    <span><i class="fa-solid fa-mobile-screen-button"></i> <strong>iPhone Lock-Screen Setup:</strong> Tap Safari's <strong>Share → Add to Home Screen</strong> so Apple allows 24/7 closed-app lock-screen alarms (or keep this tab open before locking).</span>
                `;
                return;
            }

            box.className = 'alarm-device-notice warn';
            box.innerHTML = `
                <span><i class="fa-solid fa-triangle-exclamation"></i> Lock-screen notifications aren't enabled on this phone yet.</span>
                <button type="button" class="btn btn-primary btn-sm" id="inlineEnableEventAlarmBtn">
                    <i class="fa-solid fa-bell"></i> Enable on This Phone
                </button>
            `;
            document.getElementById('inlineEnableEventAlarmBtn')?.addEventListener('click', async () => {
                this.unlockAudioOnUserGesture();
                const ok = await this.enablePushOnThisDevice();
                this.updateEventAlarmDeviceNotice();
                if (ok) {
                    this.toast('Lock-screen alerts & Phone Alarm Mode enabled on this device!', 'success');
                }
            });
        }

        updatePushPromptBanner() {
            const banner = document.getElementById('pushPromptBanner');
            if (!banner) return;

            const dismissed = sessionStorage.getItem('calindar_push_banner_dismissed') === '1';
            if (!this.user || this.calendars.length === 0 || dismissed || this.pushSubscribedOnDevice) {
                banner.hidden = true;
                return;
            }

            const muted = localStorage.getItem('calindar_notif_muted') === '1';
            if (muted) {
                banner.hidden = true;
                return;
            }

            const titleEl = document.getElementById('pushPromptTitle');
            const descEl = document.getElementById('pushPromptDesc');
            const actionBtn = document.getElementById('pushPromptActionBtn');

            if (this.isIosDevice() && !this.isStandaloneMode()) {
                titleEl.textContent = 'Add to Home Screen for iPhone Lock-Screen Alerts';
                descEl.textContent = 'Open in Safari → tap Share → Add to Home Screen, then open Calindar from your Home Screen icon.';
                actionBtn.textContent = 'How to Enable';
                banner.hidden = false;
                return;
            }

            if ('Notification' in window && Notification.permission === 'denied') {
                titleEl.textContent = 'Notifications Blocked in Browser Settings';
                descEl.textContent = 'Allow Notifications for Calindar in your phone/browser Settings so Reminder Alerts can ring.';
                actionBtn.textContent = 'Details';
                banner.hidden = false;
                return;
            }

            titleEl.textContent = 'Enable Phone & Lock-Screen Reminder Alerts';
            descEl.textContent = 'Tap Enable Alerts once on this device so your phone rings at the exact Reminder Alert time — even when locked.';
            actionBtn.textContent = 'Enable Alerts';
            banner.hidden = false;
        }

        async handlePushPromptAction() {
            if (this.isIosDevice() && !this.isStandaloneMode()) {
                this.openModal('iosInstallModal');
                return;
            }
            if ('Notification' in window && Notification.permission === 'denied') {
                this.openNotifModal();
                return;
            }
            const ok = await this.enablePushOnThisDevice();
            if (ok) {
                this.toast('Lock-screen Reminder Alerts enabled on this device!', 'success');
            }
        }

        async syncExistingPushSubscription() {
            if (!this.user || !navigator.onLine) return;
            const muted = localStorage.getItem('calindar_notif_muted') === '1';
            if (muted) {
                this.pushSubscribedOnDevice = false;
                this.updateBellUI();
                this.updatePushPromptBanner();
                return;
            }

            if (this.isIosDevice() && !this.isStandaloneMode()) {
                this.pushSubscribedOnDevice = false;
                this.updateBellUI();
                this.updatePushPromptBanner();
                return;
            }

            if (!('serviceWorker' in navigator) || !('Notification' in window)) {
                this.updateBellUI();
                this.updatePushPromptBanner();
                return;
            }

            try {
                const reg = await this.waitForActiveSwRegistration();
                if (!reg || !reg.pushManager) {
                    this.updateBellUI();
                    this.updatePushPromptBanner();
                    return;
                }

                let sub = await reg.pushManager.getSubscription();
                if (!sub && Notification.permission === 'granted') {
                    const pubKey = await this.ensureVapidKey();
                    if (pubKey) {
                        sub = await this.subscribePushManagerCleanly(reg, pubKey);
                    }
                }

                if (sub) {
                    const res = await this.api('/api/push/subscribe', {
                        method: 'POST',
                        body: {
                            subscription: sub.toJSON(),
                            device_ua: navigator.userAgent,
                        },
                    });
                    this.pushSubscribedOnDevice = true;
                    this.pushEndpoint = sub.endpoint;
                    this.lastPushError = '';
                    this.applyServerPushDevices(res);
                }
            } catch (err) {
                this.reportClientPushError('auto_sync', err);
            }

            this.updateBellUI();
            this.updatePushPromptBanner();
            this.refreshNotifModalUI();
        }

        async enablePushOnThisDevice({ silentIfUnsupported = false } = {}) {
            this.lastPushError = '';

            // 1. iPhone / iPad non-Home-Screen tab check (Apple iOS requires Home Screen PWA for Web Push)
            if (this.isIosDevice() && !this.isStandaloneMode()) {
                if (!silentIfUnsupported) {
                    this.openModal('iosInstallModal');
                }
                return false;
            }

            // 2. Secure context check (HTTPS or localhost required by W3C Push API)
            if (!window.isSecureContext) {
                this.lastPushError = 'Phone Web Push requires opening https://calindar-by-lin.vercel.app over HTTPS.';
                if (!silentIfUnsupported) {
                    this.toast(this.lastPushError, 'error');
                }
                this.refreshNotifModalUI();
                return false;
            }

            if (!('Notification' in window)) {
                this.lastPushError = 'Notifications API is unavailable in this browser. On iPhone, open from your Home Screen icon; on Android, use Chrome.';
                if (!silentIfUnsupported) {
                    this.toast(this.lastPushError, 'error');
                }
                this.refreshNotifModalUI();
                return false;
            }

            // 3. Request permission IMMEDIATELY (zero awaits beforehand to preserve mobile user-gesture activation!)
            let perm = Notification.permission;
            if (perm === 'default') {
                try {
                    perm = await Notification.requestPermission();
                } catch (err) {
                    this.reportClientPushError('request_permission', err);
                    perm = Notification.permission;
                }
            }

            if (perm !== 'granted') {
                this.lastPushError = 'Notifications are blocked in your phone or browser Settings. Allow Notifications for Calindar, then try again.';
                this.updateBellUI();
                this.updatePushPromptBanner();
                this.refreshNotifModalUI();
                if (!silentIfUnsupported) {
                    this.toast(this.lastPushError, 'error');
                }
                return false;
            }

            localStorage.setItem('calindar_notif_muted', '0');

            // 4. Register real Web Push endpoint with Service Worker + VAPID
            if (!('serviceWorker' in navigator)) {
                this.lastPushError = 'Service Workers are disabled in this browser mode (check Private/Incognito mode).';
                if (!silentIfUnsupported) this.toast(this.lastPushError, 'error');
                this.refreshNotifModalUI();
                return false;
            }

            try {
                const pubKey = await this.ensureVapidKey();
                if (!pubKey) {
                    throw new Error('Server VAPID key unavailable');
                }
                const reg = await this.waitForActiveSwRegistration();
                if (!reg || !reg.pushManager) {
                    throw new Error('PushManager unavailable in this browser');
                }

                const sub = await this.subscribePushManagerCleanly(reg, pubKey);
                const res = await this.api('/api/push/subscribe', {
                    method: 'POST',
                    body: {
                        subscription: sub.toJSON(),
                        device_ua: navigator.userAgent,
                    },
                });
                this.pushSubscribedOnDevice = true;
                this.pushEndpoint = sub.endpoint;
                this.lastPushError = '';
                this.applyServerPushDevices(res);
                this.updateBellUI();
                this.updatePushPromptBanner();
                this.refreshNotifModalUI();
                return true;
            } catch (err) {
                this.pushSubscribedOnDevice = false;
                this.reportClientPushError('push_subscribe', err);
                const rawMsg = err?.message || String(err || '');
                if (/push service error|AbortError/i.test(`${err?.name} ${rawMsg}`)) {
                    this.lastPushError = 'Push service blocked by browser (if using Brave, enable "Use Google Services for Push Messaging" in Settings, or open in Chrome).';
                } else {
                    this.lastPushError = `Could not register push on this device (${rawMsg}). Try refreshing the page once.`;
                }
                this.updateBellUI();
                this.updatePushPromptBanner();
                this.refreshNotifModalUI();
                if (!silentIfUnsupported) {
                    this.toast(this.lastPushError, 'error', '', 6500);
                }
                return false;
            }
        }

        async mutePushOnThisDevice() {
            localStorage.setItem('calindar_notif_muted', '1');
            try {
                let endpoint = this.pushEndpoint;
                if ('serviceWorker' in navigator) {
                    const reg = await navigator.serviceWorker.getRegistration('/');
                    const sub = await reg?.pushManager?.getSubscription();
                    if (sub) {
                        endpoint = sub.endpoint;
                        await sub.unsubscribe().catch(() => {});
                    }
                }
                if (endpoint && this.user) {
                    const res = await this.api('/api/push/unsubscribe', {
                        method: 'POST',
                        body: { endpoint },
                    }).catch(() => null);
                    this.applyServerPushDevices(res);
                }
            } catch {
                // ignore
            }
            this.pushSubscribedOnDevice = false;
            this.pushEndpoint = null;
            this.updateBellUI();
            this.updatePushPromptBanner();
            this.refreshNotifModalUI();
            this.toast('Reminder notifications muted on this device', 'info');
        }

        async openNotifModal() {
            this.refreshNotifModalUI();
            this.openModal('notifModal');
            if (this.user && navigator.onLine) {
                try {
                    const st = await this.api('/api/push/status');
                    this.applyServerPushDevices(st);
                    this.refreshNotifModalUI();
                } catch {
                    // ignore
                }
            }
        }

        renderNotifDevicesList() {
            const listEl = document.getElementById('notifDevicesList');
            if (!listEl) return;

            if (!this.pushDevices || this.pushDevices.length === 0) {
                listEl.innerHTML = '<span class="field-hint">No devices linked yet — tap Enable Alerts below on your phone and computer.</span>';
                return;
            }

            const myTail = this.pushEndpoint ? this.pushEndpoint.slice(-14) : '';
            listEl.innerHTML = this.pushDevices.map((d) => {
                const isThis = Boolean(myTail && d.endpoint_tail && d.endpoint_tail === myTail);
                const icon = d.is_mobile
                    ? '<i class="fa-solid fa-mobile-screen-button"></i>'
                    : '<i class="fa-solid fa-laptop"></i>';
                return `
                    <span class="notif-device-chip ${isThis ? 'this-device' : ''}">
                        ${icon}
                        <span>${escapeHtml(d.label)}${isThis ? ' (This device)' : ''}</span>
                    </span>
                `;
            }).join('');
        }

        refreshNotifModalUI() {
            const badge = document.getElementById('notifStatusBadge');
            const desc = document.getElementById('notifStatusDesc');
            const iosHint = document.getElementById('notifIosHint');
            const toggleBtn = document.getElementById('notifModalToggleBtn');
            const testBtn = document.getElementById('sendTestPushBtn');
            const testAlarmBtn = document.getElementById('sendTestAlarmBtn');
            if (!badge || !desc || !toggleBtn) return;

            const iosNeedsInstall = this.isIosDevice() && !this.isStandaloneMode();
            if (iosHint) iosHint.hidden = !iosNeedsInstall;

            this.renderNotifDevicesList();

            const muted = localStorage.getItem('calindar_notif_muted') === '1';
            const blocked = ('Notification' in window) && Notification.permission === 'denied';
            const isMobile = this.isMobileDeviceClient();

            badge.className = 'notif-status-pill';
            if (blocked) {
                badge.classList.add('blocked');
                badge.textContent = 'Blocked in Device Settings';
                desc.textContent = 'Notifications are blocked in your browser or phone Settings. Allow Notifications for Calindar in Settings, then tap Retry below.';
                toggleBtn.innerHTML = '<i class="fa-solid fa-bell"></i><span>Retry Enabling Alerts</span>';
                if (testBtn) testBtn.disabled = true;
                if (testAlarmBtn) testAlarmBtn.disabled = true;
            } else if (this.lastPushError) {
                badge.classList.add('blocked');
                badge.textContent = 'Setup Action Needed';
                desc.textContent = this.lastPushError;
                toggleBtn.innerHTML = '<i class="fa-solid fa-bell"></i><span>Try Enabling Alerts Again</span>';
                if (testBtn) testBtn.disabled = false;
                if (testAlarmBtn) testAlarmBtn.disabled = false;
            } else if (this.pushSubscribedOnDevice && !muted) {
                badge.classList.add('active');
                badge.textContent = isMobile
                    ? '✓ Phone Lock-Screen Push Active'
                    : '✓ Computer Push Active';
                if (!isMobile && !this.hasMobileDeviceSubscribed) {
                    desc.textContent = 'Alerts are active on this computer. To receive notifications on your phone too, open Calindar on your phone and tap Enable Alerts once.';
                } else {
                    desc.textContent = 'Encrypted background Web Push + Phone Alarm Mode are active. Lock-screen alerts and repeated alarm bursts will ring right on time.';
                }
                toggleBtn.innerHTML = '<i class="fa-regular fa-bell-slash"></i><span>Mute Alerts on This Device</span>';
                if (testBtn) {
                    testBtn.disabled = false;
                    testBtn.innerHTML = `<i class="fa-regular fa-paper-plane"></i><span>Send Test Alert (${Math.max(1, this.pushDevices.length)} Connected Device${this.pushDevices.length === 1 ? '' : 's'})</span>`;
                }
                if (testAlarmBtn) testAlarmBtn.disabled = false;
            } else {
                badge.textContent = muted ? 'Muted on This Device' : 'Not Enabled on This Device Yet';
                desc.textContent = iosNeedsInstall
                    ? 'Add Calindar to your iPhone/iPad Home Screen first, then open it from your Home Screen and tap Enable Alerts.'
                    : 'Tap Enable Alerts below on this device to link lock-screen push reminders and Phone Alarm Mode.';
                toggleBtn.innerHTML = '<i class="fa-solid fa-bell"></i><span>Enable Alerts on This Device</span>';
                if (testBtn) {
                    testBtn.disabled = false;
                    testBtn.innerHTML = '<i class="fa-regular fa-paper-plane"></i><span>Enable &amp; Send Test Alert</span>';
                }
                if (testAlarmBtn) testAlarmBtn.disabled = false;
            }
        }

        async handleNotifModalToggle() {
            if (this.pushSubscribedOnDevice) {
                await this.mutePushOnThisDevice();
            } else {
                const ok = await this.enablePushOnThisDevice();
                if (ok) {
                    this.toast('Lock-screen Reminder Alerts enabled on this device!', 'success');
                }
            }
        }

        async sendTestPush() {
            const btn = document.getElementById('sendTestPushBtn');
            if (btn) btn.disabled = true;
            try {
                if (!this.pushSubscribedOnDevice) {
                    const ok = await this.enablePushOnThisDevice();
                    if (!ok) return;
                }
                const res = await this.api('/api/push/test', {
                    method: 'POST',
                    body: {
                        endpoint: this.pushEndpoint,
                        target: 'all',
                    },
                });
                this.applyServerPushDevices(res);
                this.toast(res.message || 'Test alert sent!', 'success', '', 6500);
            } catch (err) {
                this.toast(err.message || 'Failed to send test push alert', 'error', '', 6500);
            } finally {
                if (btn) btn.disabled = false;
                this.refreshNotifModalUI();
            }
        }

        previewLoudAlarmNow() {
            this.unlockAudioOnUserGesture();
            this.closeModal('notifModal');
            const previewKey = `preview-alarm-${Date.now()}`;
            this.triggerRingingAlarm({
                alarm_mode: true,
                alarm_key: previewKey,
                dispatch_key: previewKey,
                event_title: 'Alarm Sound & Vibration Check',
                title: '⏰ Alarm Sound & Vibration Check',
                body: 'Loud speaker alarm is active! Tap Stop Alarm below.',
                tag: `calindar-${previewKey}`,
                burst_index: 1,
                total_bursts: 1,
                is_preview: true,
            });
        }

        async sendTestRingingAlarm() {
            this.unlockAudioOnUserGesture();
            const btn = document.getElementById('sendTestAlarmBtn');
            await this.runLocked('test_alarm_push', btn, 'Arming 5s Alarm...', async () => {
                try {
                    const isIosTab = this.isIosDevice() && !this.isStandaloneMode();
                    if (!this.pushSubscribedOnDevice && !isIosTab) {
                        await this.enablePushOnThisDevice({ silentIfUnsupported: true });
                    }

                    const delaySec = 5;
                    const localKey = `test-alarm-local-${Date.now()}`;
                    let alarmKey = localKey;
                    let ackToken = '';
                    let serverMsg = 'Lock your phone screen NOW! Loud alarm rings in 5 seconds.';

                    if (this.pushSubscribedOnDevice) {
                        const res = await this.api('/api/push/test-alarm', {
                            method: 'POST',
                            body: { delay_seconds: delaySec },
                        });
                        this.applyServerPushDevices(res);
                        alarmKey = res.alarm_key || localKey;
                        ackToken = res.ack_token || '';
                        if (res.message) serverMsg = res.message;
                    }

                    // Arm hardware-clocked <audio> standby bridge so even while the phone screen is locked,
                    // loud continuous alarm audio + Web Push bursts fire right at T+5s!
                    const alarmPayload = {
                        alarm_mode: true,
                        alarm_key: alarmKey,
                        ack_token: ackToken,
                        dispatch_key: alarmKey,
                        event_title: 'Calindar Phone Alarm Test',
                        title: '⏰ Calindar Phone Alarm Test',
                        body: 'Locked-screen & loud speaker alarm test! Tap Stop Alarm or Snooze.',
                        tag: `calindar-${alarmKey}-b1`,
                        burst_index: 1,
                        total_bursts: 5,
                    };
                    this.queueClientLockedScreenAlarm(Date.now() + delaySec * 1000, alarmPayload);
                    setTimeout(() => this.checkScheduledClientAlarms(), delaySec * 1000 + 250);

                    this.closeModal('notifModal');
                    this.toast(
                        serverMsg,
                        'reminder',
                        '⏰ LOCK YOUR PHONE NOW (5s)',
                        8500
                    );
                } catch (err) {
                    this.toast(err.message || 'Could not start test alarm', 'error', '', 6500);
                } finally {
                    this.refreshNotifModalUI();
                }
            });
        }

        isStandaloneMode() {
            return (
                window.matchMedia?.('(display-mode: standalone)').matches ||
                window.navigator.standalone === true
            );
        }

        isIosDevice() {
            const ua = window.navigator.userAgent || '';
            return /iPad|iPhone|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
        }

        isIosSafari() {
            return this.isIosDevice() && !this.isStandaloneMode();
        }

        initPwaInstallAndConnectivity() {
            const updateInstallButtons = () => {
                const canShow = !this.isStandaloneMode() && (Boolean(this.deferredInstallPrompt) || this.isIosSafari());
                const b1 = document.getElementById('installPwaBtn');
                const b2 = document.getElementById('authInstallBtn');
                if (b1) b1.hidden = !canShow;
                if (b2) b2.hidden = !canShow;
            };

            window.addEventListener('beforeinstallprompt', (e) => {
                e.preventDefault();
                this.deferredInstallPrompt = e;
                updateInstallButtons();
            });

            window.addEventListener('appinstalled', () => {
                this.deferredInstallPrompt = null;
                updateInstallButtons();
                this.toast('Calindar installed to your device!', 'success');
            });

            updateInstallButtons();

            const syncConnectivityUI = async () => {
                const online = navigator.onLine;
                const banner = document.getElementById('offlineBanner');
                if (banner) banner.hidden = online;
                const isLive = online && (this.realtimeMode === 'polling' || Boolean(this.socket?.connected));
                this.updateSyncBadge(isLive);
                if (online && this.user) {
                    try {
                        await this.refreshAllData();
                    } catch {
                        // ignore transient reconnect race
                    }
                }
            };

            window.addEventListener('online', syncConnectivityUI);
            window.addEventListener('offline', syncConnectivityUI);
            if (!navigator.onLine) {
                const banner = document.getElementById('offlineBanner');
                if (banner) banner.hidden = false;
            }
        }

        async triggerInstallFlow() {
            if (this.deferredInstallPrompt) {
                this.deferredInstallPrompt.prompt();
                await this.deferredInstallPrompt.userChoice.catch(() => {});
                this.deferredInstallPrompt = null;
                document.getElementById('installPwaBtn').hidden = true;
                document.getElementById('authInstallBtn').hidden = true;
                return;
            }
            if (this.isIosSafari()) {
                this.openModal('iosInstallModal');
            }
        }

        saveOfflineSnapshot() {
            if (!this.user) return;
            try {
                const payload = {
                    user: this.user,
                    calendars: this.calendars,
                    events: this.events,
                    notes: this.notes,
                    savedAt: Date.now(),
                };
                localStorage.setItem('calindar_last_user', JSON.stringify(this.user));
                localStorage.setItem(`calindar_snapshot_${this.user.id}`, JSON.stringify(payload));
            } catch {
                // ignore storage quota errors
            }
        }

        loadOfflineSnapshot(userId) {
            try {
                const raw = localStorage.getItem(`calindar_snapshot_${userId}`);
                return raw ? JSON.parse(raw) : null;
            } catch {
                return null;
            }
        }

        // ---------------------------------------------------------------------
        // Invite Link (?join=CODE) & PWA Shortcut (?action=...)
        // ---------------------------------------------------------------------

        captureUrlParams() {
            const params = new URLSearchParams(window.location.search);
            const joinCode = params.get('join');
            const action = params.get('action');

            if (joinCode) {
                const clean = joinCode.replace(/[^a-zA-Z0-9]/g, '').toUpperCase();
                if (clean) {
                    sessionStorage.setItem('calindar_pending_join', clean);
                }
            }
            if (action === 'new-event' || action === 'reminders') {
                this.pendingShortcutAction = action;
            }

            if (joinCode || action || params.get('source') || params.get('alarm_ring')) {
                window.history.replaceState({}, '', '/');
            }

            const pending = sessionStorage.getItem('calindar_pending_join');
            if (pending) {
                const banner = document.getElementById('pendingInviteBanner');
                const txt = document.getElementById('pendingInviteText');
                if (banner && txt) {
                    const formatted = pending.length === 8 ? `${pending.slice(0, 4)}-${pending.slice(4)}` : pending;
                    txt.textContent = `Code ${formatted} detected — sign in or create an account to join.`;
                    banner.hidden = false;
                }
            }
        }

        // ---------------------------------------------------------------------
        // API Helper
        // ---------------------------------------------------------------------

        async runLocked(lockKey, btnEl, busyLabel, fn) {
            if (this.pendingLocks.has(lockKey)) {
                return undefined;
            }
            this.pendingLocks.add(lockKey);
            let prevHtml = null;
            let prevDisabled = false;
            if (btnEl) {
                prevHtml = btnEl.innerHTML;
                prevDisabled = btnEl.disabled;
                btnEl.disabled = true;
                btnEl.classList.add('is-busy');
                btnEl.setAttribute('aria-busy', 'true');
                if (busyLabel !== null) {
                    btnEl.innerHTML = busyLabel
                        ? `<i class="fa-solid fa-circle-notch fa-spin"></i> <span>${escapeHtml(busyLabel)}</span>`
                        : `<i class="fa-solid fa-circle-notch fa-spin"></i>`;
                }
            }
            try {
                return await fn();
            } finally {
                this.pendingLocks.delete(lockKey);
                if (btnEl) {
                    btnEl.classList.remove('is-busy');
                    btnEl.removeAttribute('aria-busy');
                    if (prevHtml !== null) {
                        btnEl.innerHTML = prevHtml;
                    }
                    btnEl.disabled = prevDisabled;
                }
            }
        }

        async api(url, options = {}) {
            const isFormData = (typeof FormData !== 'undefined') && (options.body instanceof FormData);
            const headers = {
                'X-Requested-With': 'CalindarPWA',
                ...(options.headers || {}),
            };
            if (!isFormData && !headers['Content-Type']) {
                headers['Content-Type'] = 'application/json';
            }
            const opts = {
                credentials: 'same-origin',
                ...options,
                headers,
            };
            if (opts.body && !isFormData && typeof opts.body !== 'string') {
                opts.body = JSON.stringify(opts.body);
            }
            const res = await fetch(url, opts);
            let data = null;
            const contentType = res.headers.get('content-type') || '';
            if (contentType.includes('application/json')) {
                data = await res.json();
            }
            if (!res.ok) {
                const msg = (data && data.error) ? data.error : `Request failed (${res.status})`;
                if (res.status === 401 && this.user && !url.startsWith('/api/auth/') && !url.startsWith('/api/imports/')) {
                    this.user = null;
                    localStorage.removeItem('calindar_last_user');
                    this.closeAllModals();
                    this.showAuthView();
                }
                const err = new Error(msg);
                err.status = res.status;
                err.payload = data;
                throw err;
            }
            return data;
        }

        // ---------------------------------------------------------------------
        // Bootstrap & Auth Flows
        // ---------------------------------------------------------------------

        async bootstrap() {
            try {
                const me = await this.api('/api/auth/me');
                if (me.authenticated && me.user) {
                    await this.enterWorkspace(me.user);
                } else {
                    localStorage.removeItem('calindar_last_user');
                    this.showAuthView();
                }
            } catch {
                // Offline cold launch fallback: load last authenticated user's cached schedule!
                try {
                    const cachedUser = JSON.parse(localStorage.getItem('calindar_last_user') || 'null');
                    if (cachedUser && !navigator.onLine) {
                        await this.enterWorkspace(cachedUser, true);
                        return;
                    }
                } catch {
                    // fall through
                }
                this.showAuthView();
            }
        }

        showAuthView() {
            document.getElementById('workspaceView').hidden = true;
            document.getElementById('authView').hidden = false;
            this.stopReminderEngine();
            this.stopPollingSync();
            if (this.socket) {
                this.socket.disconnect();
                this.socket = null;
            }
        }

        switchAuthTab(mode) {
            const isLogin = mode === 'login';
            document.getElementById('tabLogin').classList.toggle('active', isLogin);
            document.getElementById('tabLogin').setAttribute('aria-selected', String(isLogin));
            document.getElementById('tabRegister').classList.toggle('active', !isLogin);
            document.getElementById('tabRegister').setAttribute('aria-selected', String(!isLogin));
            document.getElementById('loginForm').hidden = !isLogin;
            document.getElementById('registerForm').hidden = isLogin;
            document.getElementById('loginError').hidden = true;
            document.getElementById('registerError').hidden = true;
        }

        async handleLogin(e) {
            e.preventDefault();
            const errBox = document.getElementById('loginError');
            errBox.hidden = true;
            const username = document.getElementById('loginUsername').value.trim();
            const password = document.getElementById('loginPassword').value;
            const btn = document.getElementById('loginSubmitBtn');

            await this.runLocked('auth_login', btn, 'Signing in...', async () => {
                try {
                    const res = await this.api('/api/auth/login', {
                        method: 'POST',
                        body: { username, password },
                    });
                    document.getElementById('loginForm').reset();
                    await this.enterWorkspace(res.user);
                    this.toast(`Welcome back, ${res.user.display_name}!`, 'success');
                } catch (err) {
                    errBox.textContent = err.message;
                    errBox.hidden = false;
                }
            });
        }

        async handleRegister(e) {
            e.preventDefault();
            const errBox = document.getElementById('registerError');
            errBox.hidden = true;

            const username = document.getElementById('regUsername').value.trim();
            const display_name = document.getElementById('regDisplayName').value.trim();
            const password = document.getElementById('regPassword').value;
            const selectedSwatch = document.querySelector('#regColorSwatches .swatch.selected');
            const avatar_color = selectedSwatch ? selectedSwatch.dataset.color : '#C86D51';
            const btn = document.getElementById('registerSubmitBtn');

            await this.runLocked('auth_register', btn, 'Creating account...', async () => {
                try {
                    const res = await this.api('/api/auth/register', {
                        method: 'POST',
                        body: { username, display_name, password, avatar_color },
                    });
                    document.getElementById('registerForm').reset();
                    document.getElementById('usernameHint').textContent = '';
                    await this.enterWorkspace(res.user);
                    this.toast(`Welcome to Calindar, ${res.user.display_name}!`, 'success');
                } catch (err) {
                    errBox.textContent = err.message;
                    errBox.hidden = false;
                }
            });
        }

        async checkRegUsername() {
            const val = document.getElementById('regUsername').value.trim();
            const hint = document.getElementById('usernameHint');
            if (!val) {
                hint.textContent = '';
                hint.className = 'field-hint';
                return;
            }
            try {
                const res = await this.api(`/api/auth/check-username?username=${encodeURIComponent(val)}`);
                hint.textContent = res.message;
                hint.className = `field-hint ${res.available ? 'ok' : 'taken'}`;
            } catch {
                hint.textContent = '';
            }
        }

        async handleLogout() {
            let endpoint = this.pushEndpoint;
            try {
                if (!endpoint && 'serviceWorker' in navigator) {
                    const reg = await navigator.serviceWorker.getRegistration('/');
                    const sub = await reg?.pushManager?.getSubscription();
                    if (sub) endpoint = sub.endpoint;
                }
            } catch {
                // ignore
            }
            try {
                await this.api('/api/auth/logout', {
                    method: 'POST',
                    body: { endpoint: endpoint || '' },
                });
            } catch {
                // ignore
            }
            localStorage.removeItem('calindar_last_user');
            this.user = null;
            this.calendars = [];
            this.events = [];
            this.notes = [];
            this.pushSubscribedOnDevice = false;
            this.pushEndpoint = null;
            this.knownEventIds.clear();
            this.initializedKnownEvents = false;
            this.seenPartnerEventNotifs.clear();
            this.storedImportDocs = [];
            this.activeImportDoc = null;
            this.activePersonExtraction = null;
            this.selectedImportEntryKeys.clear();
            this.importEntryTimeOverrides = {};
            this.legendEditsDirty = false;
            this.stopAlarmRingingLoop();
            this.closeMobileDrawers();
            this.showAuthView();
            this.toast('Signed out', 'info');
        }

        // ---------------------------------------------------------------------
        // Entering Workspace & Real-Time Socket Connection
        // ---------------------------------------------------------------------

        async enterWorkspace(user, offlineFallback = false) {
            this.user = user;
            document.getElementById('authView').hidden = true;
            document.getElementById('workspaceView').hidden = false;
            this.renderUserFooter();
            this.updateBellUI();

            if (offlineFallback) {
                const snap = this.loadOfflineSnapshot(user.id);
                if (snap) {
                    this.calendars = snap.calendars || [];
                    this.events = snap.events || [];
                    this.notes = snap.notes || [];
                }
                this.renderEverything();
            } else {
                await this.refreshAllData();
                this.connectSocket();
                this.syncExistingPushSubscription().catch(() => {});
            }

            this.startReminderEngine();
            this.checkPendingSwAlarm().catch(() => {});

            if (!this._alarmVisibilityBound) {
                this._alarmVisibilityBound = true;
                document.addEventListener('visibilitychange', () => {
                    if (document.visibilityState === 'visible') {
                        if ('serviceWorker' in navigator) {
                            navigator.serviceWorker.getRegistration('/').then((r) => r?.update().catch(() => {})).catch(() => {});
                        }
                        if (this.user) {
                            this.checkPendingSwAlarm().catch(() => {});
                        }
                    }
                });
            }

            // Pending invite code
            const pendingCode = sessionStorage.getItem('calindar_pending_join');
            if (pendingCode && !offlineFallback) {
                sessionStorage.removeItem('calindar_pending_join');
                const banner = document.getElementById('pendingInviteBanner');
                if (banner) banner.hidden = true;
                this.openJoinModal(pendingCode);
            }

            // PWA Home Screen Shortcut action
            if (this.pendingShortcutAction) {
                const act = this.pendingShortcutAction;
                this.pendingShortcutAction = null;
                if (act === 'new-event' && this.calendars.length > 0) {
                    this.openEventModal();
                } else if (act === 'reminders') {
                    this.openRightDrawer();
                }
            }
        }

        renderUserFooter() {
            if (!this.user) return;
            const av = document.getElementById('currentUserAvatar');
            av.textContent = initialsOf(this.user.display_name);
            av.style.background = this.user.avatar_color || '#C86D51';
            document.getElementById('currentUserDisplay').textContent = this.user.display_name;
            document.getElementById('currentUserHandle').textContent = `@${this.user.username}`;
            document.getElementById('emptyWelcomeTitle').textContent = `Hi ${this.user.display_name}, welcome to Calindar!`;
        }

        async refreshAllData() {
            const pendingOptimisticEvents = this.events.filter(e => e._optimistic);
            const pendingOptimisticNotes = this.notes.filter(n => n._optimistic);
            try {
                const bundle = await this.api('/api/workspace');
                this.calendars = bundle.calendars || [];
                const serverEvents = (bundle.events || []).filter(e => !this.optimisticDeletedEventIds.has(e.id));
                const serverNotes = (bundle.notes || []).filter(n => !this.optimisticDeletedNoteIds.has(n.id));
                this.events = [...serverEvents, ...pendingOptimisticEvents];
                this.notes = [...pendingOptimisticNotes, ...serverNotes];
                if (bundle.vapid_public_key) {
                    this.vapidPublicKey = bundle.vapid_public_key;
                }
                if (typeof bundle.subscribed_devices === 'number') {
                    this.subscribedDevicesCount = bundle.subscribed_devices;
                }
                if (Array.isArray(bundle.push_devices)) {
                    this.pushDevices = bundle.push_devices;
                }
                if (typeof bundle.has_mobile_device === 'boolean') {
                    this.hasMobileDeviceSubscribed = bundle.has_mobile_device;
                }

                for (const cal of this.calendars) {
                    if (Array.isArray(cal.online_user_ids)) {
                        this.presenceByCal[cal.id] = new Set(cal.online_user_ids);
                    }
                }

                // Notify partner in foreground polling mode when new events arrive from a partner
                if (!this.initializedKnownEvents) {
                    this.knownEventIds = new Set(this.events.map(e => e.id));
                    this.initializedKnownEvents = true;
                } else {
                    for (const ev of this.events) {
                        if (!this.knownEventIds.has(ev.id)) {
                            this.knownEventIds.add(ev.id);
                            const creatorId = ev.created_by_id ?? ev.creator?.id;
                            if (
                                creatorId &&
                                creatorId !== this.user?.id &&
                                !this.seenPartnerEventNotifs.has(ev.id)
                            ) {
                                this.seenPartnerEventNotifs.add(ev.id);
                                const actorName = ev.creator?.display_name || 'Your partner';
                                const st = parseLocalISO(ev.start_time);
                                const whenStr = st ? this.describeRelativeDate(st, Boolean(ev.all_day)) : '';
                                const body = [whenStr, ev.calendar_name || 'Shared Calendar']
                                    .filter(Boolean)
                                    .join(' · ');
                                this.fireAlert(
                                    `${ev.calendar_emoji || '💑'} ${actorName} added "${ev.title}"`,
                                    body,
                                    `calindar-partner-new-ev-${ev.id}`
                                );
                            }
                        }
                    }
                }

                this.saveOfflineSnapshot();
            } catch (err) {
                const snap = this.user ? this.loadOfflineSnapshot(this.user.id) : null;
                if (snap) {
                    this.calendars = snap.calendars || [];
                    this.events = snap.events || [];
                    this.notes = snap.notes || [];
                } else {
                    throw err;
                }
            }

            if (this.activeCalendarId !== 'all' && !this.calendars.some(c => c.id === this.activeCalendarId)) {
                this.activeCalendarId = this.calendars.length === 1 ? this.calendars[0].id : 'all';
            } else if (this.calendars.length === 1 && this.activeCalendarId === 'all') {
                this.activeCalendarId = this.calendars[0].id;
            }

            this.renderEverything();
            this.scheduleNextExactTimer();
            if (this.mediaUnlocked && !this.activeRingingAlarm) {
                this.syncLockedScreenAudioStandby();
            }
        }

        updateSyncBadge(live) {
            const dot = document.querySelector('#syncStatusBadge .status-dot');
            const txt = document.getElementById('syncStatusText');
            if (dot) {
                dot.classList.toggle('live', live);
                dot.classList.toggle('offline', !live);
            }
            if (txt) {
                txt.textContent = !navigator.onLine ? 'Offline' : (live ? 'Live' : 'Syncing');
            }
        }

        startPollingSync() {
            this.stopPollingSync();
            this.updateSyncBadge(navigator.onLine);

            this.pollSyncTimer = setInterval(() => {
                if (!this.user || !navigator.onLine || document.visibilityState !== 'visible') return;
                if (this.pendingLocks.size > 0) return;
                if (document.querySelector('.modal-backdrop:not([hidden])')) return;
                this.refreshAllData().catch(() => {});
            }, 10000);

            if (!this._visibilitySyncBound) {
                this._visibilitySyncBound = true;
                document.addEventListener('visibilitychange', () => {
                    if (document.visibilityState === 'visible' && this.user && navigator.onLine && this.realtimeMode === 'polling') {
                        this.refreshAllData().catch(() => {});
                    }
                });
            }
        }

        stopPollingSync() {
            if (this.pollSyncTimer) {
                clearInterval(this.pollSyncTimer);
                this.pollSyncTimer = null;
            }
        }

        connectSocket() {
            if (this.realtimeMode === 'polling' || typeof io === 'undefined') {
                this.startPollingSync();
                return;
            }
            if (this.socket) {
                this.socket.disconnect();
            }

            this.socket = io({ transports: ['polling', 'websocket'] });

            this.socket.on('connect', () => {
                this.updateSyncBadge(true);
                this.socket.emit('sync_rooms');
            });

            this.socket.on('disconnect', () => {
                this.updateSyncBadge(false);
            });

            this.socket.on('presence_snapshot', (data) => {
                if (data && data.presence) {
                    for (const [calId, uids] of Object.entries(data.presence)) {
                        this.presenceByCal[Number(calId)] = new Set(uids);
                    }
                    this.renderSidebar();
                }
            });

            this.socket.on('presence_updated', (data) => {
                if (data && data.calendar_id) {
                    this.presenceByCal[data.calendar_id] = new Set(data.online_user_ids || []);
                    this.renderSidebar();
                }
            });

            this.socket.on('event_created', (data) => {
                if (!data || !data.event) return;
                this.knownEventIds.add(data.event.id);
                this.upsertEventLocal(data.event);
                if (data.actor_id !== this.user?.id && !this.seenPartnerEventNotifs.has(data.event.id)) {
                    this.seenPartnerEventNotifs.add(data.event.id);
                    const st = parseLocalISO(data.event.start_time);
                    const whenStr = st ? this.describeRelativeDate(st, Boolean(data.event.all_day)) : '';
                    const body = [whenStr, data.event.calendar_name || 'Shared Calendar'].filter(Boolean).join(' · ');
                    this.fireAlert(
                        `${data.event.calendar_emoji || '💑'} ${data.actor_name || 'Partner'} added "${data.event.title}"`,
                        body,
                        `calindar-partner-new-ev-${data.event.id}`
                    );
                }
            });

            this.socket.on('event_updated', (data) => {
                if (!data || !data.event) return;
                this.upsertEventLocal(data.event);
                if (data.actor_id !== this.user?.id) {
                    this.toast(`${data.actor_name || 'Partner'} updated "${data.event.title}"`, 'info');
                }
            });

            this.socket.on('event_deleted', (data) => {
                if (!data || !data.event_id) return;
                this.removeEventLocal(data.event_id);
                if (data.actor_id !== this.user?.id) {
                    this.toast(`${data.actor_name || 'Partner'} removed an event`, 'info');
                }
            });

            this.socket.on('note_created', (data) => {
                if (!data || !data.note) return;
                this.upsertNoteLocal(data.note);
                if (data.actor_id !== this.user?.id) {
                    this.toast(`${data.actor_name || 'Partner'} added a reminder: "${data.note.text}"`, 'info');
                }
            });

            this.socket.on('note_updated', (data) => {
                if (!data || !data.note) return;
                this.upsertNoteLocal(data.note);
            });

            this.socket.on('note_deleted', (data) => {
                if (!data || !data.note_id) return;
                this.notes = this.notes.filter(n => n.id !== data.note_id);
                this.saveOfflineSnapshot();
                this.renderEverything();
            });

            this.socket.on('notes_cleared', (data) => {
                if (!data || !data.calendar_id) return;
                this.notes = this.notes.filter(n => !(n.calendar_id === data.calendar_id && n.completed));
                this.saveOfflineSnapshot();
                this.renderEverything();
            });

            this.socket.on('calendar_updated', async (data) => {
                await this.refreshAllData();
                if (data && data.notice && data.actor_id !== this.user?.id) {
                    this.toast(data.notice, 'info');
                }
            });

            this.socket.on('calendar_deleted', async (data) => {
                await this.refreshAllData();
                if (data && data.actor_id !== this.user?.id) {
                    this.toast(`Calendar "${data.calendar_name}" was deleted`, 'info');
                }
            });

            this.socket.on('member_removed', async (data) => {
                await this.refreshAllData();
                if (data && data.removed_user_id === this.user?.id) {
                    this.toast('You were removed from a shared calendar', 'info');
                }
            });
        }

        upsertEventLocal(ev) {
            const idx = this.events.findIndex(e => e.id === ev.id);
            if (idx >= 0) {
                this.events[idx] = ev;
            } else {
                this.events.push(ev);
            }
            this.recomputeCalendarCounts();
            this.saveOfflineSnapshot();
            this.renderEverything();
            this.scheduleNextExactTimer();
            if (this.mediaUnlocked && !this.activeRingingAlarm) {
                this.syncLockedScreenAudioStandby();
            }
        }

        removeEventLocal(eventId) {
            this.events = this.events.filter(e => e.id !== eventId);
            this.recomputeCalendarCounts();
            this.saveOfflineSnapshot();
            this.renderEverything();
            this.scheduleNextExactTimer();
            if (this.mediaUnlocked && !this.activeRingingAlarm) {
                this.syncLockedScreenAudioStandby();
            }
        }

        upsertNoteLocal(note) {
            const idx = this.notes.findIndex(n => n.id === note.id);
            if (idx >= 0) {
                this.notes[idx] = note;
            } else {
                this.notes.unshift(note);
            }
            this.recomputeCalendarCounts();
            this.saveOfflineSnapshot();
            this.renderEverything();
            this.scheduleNextExactTimer();
            if (this.mediaUnlocked && !this.activeRingingAlarm) {
                this.syncLockedScreenAudioStandby();
            }
        }

        recomputeCalendarCounts() {
            for (const cal of this.calendars) {
                cal.events_count = this.events.filter(e => e.calendar_id === cal.id).length;
                cal.pending_notes_count = this.notes.filter(n => n.calendar_id === cal.id && !n.completed).length;
            }
        }

        // ---------------------------------------------------------------------
        // Filtering & State Selectors
        // ---------------------------------------------------------------------

        getActiveCalendar() {
            if (this.activeCalendarId === 'all') return null;
            return this.calendars.find(c => c.id === this.activeCalendarId) || null;
        }

        getFilteredBaseEvents() {
            const q = this.searchQuery.trim().toLowerCase();
            return this.events.filter(ev => {
                if (this.activeCalendarId !== 'all' && ev.calendar_id !== this.activeCalendarId) {
                    return false;
                }
                if (this.categoryFilter !== 'all' && ev.category !== this.categoryFilter) {
                    return false;
                }
                if (q) {
                    const hay = `${ev.title} ${ev.description} ${ev.location} ${ev.calendar_name} ${ev.creator?.display_name || ''}`.toLowerCase();
                    if (!hay.includes(q)) return false;
                }
                return true;
            });
        }

        getFilteredNotes() {
            const q = this.searchQuery.trim().toLowerCase();
            return this.notes
                .filter(n => {
                    if (this.activeCalendarId !== 'all' && n.calendar_id !== this.activeCalendarId) {
                        return false;
                    }
                    if (q && !n.text.toLowerCase().includes(q)) {
                        return false;
                    }
                    return true;
                })
                .sort((a, b) => Number(a.completed) - Number(b.completed));
        }

        // ---------------------------------------------------------------------
        // Master Render Pipeline
        // ---------------------------------------------------------------------

        renderEverything() {
            const hasCals = this.calendars.length > 0;
            document.getElementById('noCalendarsState').hidden = hasCals;
            document.getElementById('calendarStage').hidden = !hasCals;
            document.getElementById('newEventPrimaryBtn').disabled = !hasCals;

            // Update mobile pending reminders badge
            const pendingCount = this.getFilteredNotes().filter(n => !n.completed).length;
            const mobBadge = document.getElementById('mobileNotesBadge');
            if (mobBadge) {
                mobBadge.textContent = String(pendingCount);
                mobBadge.hidden = pendingCount === 0;
            }

            this.renderSidebar();
            if (hasCals) {
                this.renderToolbarHeading();
                this.renderCalendarCanvas();
            }
            this.renderInspector();
            this.updatePushPromptBanner();
            this.updateAiPromoBanner();
        }

        updateAiPromoBanner() {
            const banner = document.getElementById('aiImportPromoBanner');
            if (!banner) return;
            const dismissed = localStorage.getItem('calindar_ai_promo_dismissed') === '1';
            banner.hidden = dismissed || this.calendars.length === 0;
        }

        renderSidebar() {
            document.getElementById('allEventsCount').textContent = String(this.events.length);
            const allBtn = document.getElementById('allCalendarsBtn');
            allBtn.classList.toggle('active', this.activeCalendarId === 'all');

            const listEl = document.getElementById('calendarNavList');
            listEl.innerHTML = this.calendars.map(cal => {
                const isActive = cal.id === this.activeCalendarId;
                return `
                    <button type="button" class="cal-nav-item ${isActive ? 'active' : ''}" data-cal-id="${cal.id}">
                        <span class="cal-emoji">${escapeHtml(cal.emoji || '💑')}</span>
                        <span class="cal-item-name">${escapeHtml(cal.name)}</span>
                        <span class="cal-color-bar" style="background:${escapeHtml(cal.color)}"></span>
                        <span class="cal-count">${cal.events_count}</span>
                    </button>
                `;
            }).join('');

            listEl.querySelectorAll('.cal-nav-item').forEach(btn => {
                btn.addEventListener('click', () => {
                    this.activeCalendarId = Number(btn.dataset.calId);
                    this.closeMobileDrawers();
                    this.renderEverything();
                });
            });

            const activeCal = this.getActiveCalendar();
            const spaceCard = document.getElementById('activeSpaceCard');
            if (!activeCal) {
                spaceCard.hidden = true;
                return;
            }

            spaceCard.hidden = false;
            document.getElementById('sidebarShareCode').textContent = activeCal.formatted_share_code;

            const onlineSet = this.presenceByCal[activeCal.id] || new Set();
            const membersEl = document.getElementById('sidebarMembersList');
            membersEl.innerHTML = (activeCal.members || []).map(m => {
                const isOnline = onlineSet.has(m.id) || m.id === this.user?.id;
                const isMe = m.id === this.user?.id;
                return `
                    <div class="member-chip">
                        <span class="avatar" style="background:${escapeHtml(m.avatar_color)}">
                            ${escapeHtml(initialsOf(m.display_name))}
                            ${isOnline ? '<span class="presence-dot" title="Online now"></span>' : ''}
                        </span>
                        <span class="member-chip-name">${escapeHtml(m.display_name)}${isMe ? ' (You)' : ''}</span>
                        <span class="role-tag">${m.is_owner ? 'Owner' : (isOnline ? 'Online' : 'Partner')}</span>
                    </div>
                `;
            }).join('');
        }

        renderToolbarHeading() {
            const titleEl = document.getElementById('periodTitle');
            const subEl = document.getElementById('activeCalendarSubtitle');
            const activeCal = this.getActiveCalendar();

            if (this.viewMode === 'month') {
                titleEl.textContent = `${MONTH_NAMES[this.viewDate.getMonth()]} ${this.viewDate.getFullYear()}`;
            } else if (this.viewMode === 'week') {
                const ws = this.getWeekStart(this.viewDate);
                const we = new Date(ws);
                we.setDate(ws.getDate() + 6);
                if (ws.getMonth() === we.getMonth()) {
                    titleEl.textContent = `${SHORT_MONTHS[ws.getMonth()]} ${ws.getDate()} – ${we.getDate()}, ${ws.getFullYear()}`;
                } else {
                    titleEl.textContent = `${SHORT_MONTHS[ws.getMonth()]} ${ws.getDate()} – ${SHORT_MONTHS[we.getMonth()]} ${we.getDate()}`;
                }
            } else {
                titleEl.textContent = `From ${SHORT_MONTHS[this.viewDate.getMonth()]} ${this.viewDate.getDate()}, ${this.viewDate.getFullYear()}`;
            }

            subEl.textContent = activeCal
                ? `${activeCal.emoji} ${activeCal.name} · ${activeCal.members_count} ${activeCal.members_count === 1 ? 'member' : 'partners'}`
                : `✨ All Shared Spaces (${this.calendars.length})`;
        }

        getWeekStart(d) {
            const s = startOfDay(d);
            s.setDate(s.getDate() - s.getDay());
            return s;
        }

        isPastCalendarDay(d) {
            return startOfDay(d).getTime() < startOfDay(new Date()).getTime();
        }

        renderCalendarCanvas() {
            const canvas = document.getElementById('calendarCanvas');
            if (this.viewMode === 'month') {
                this.renderMonthView(canvas);
            } else if (this.viewMode === 'week') {
                this.renderWeekView(canvas);
            } else {
                this.renderAgendaView(canvas);
            }
        }

        renderDayTimelineHtml(dayOccs) {
            if (dayOccs.length === 0) {
                return `<div class="muted-empty">Nothing scheduled on this day yet.</div>`;
            }
            return dayOccs.map(occ => `
                <div class="day-event-row cat-${escapeHtml(occ.category)}" data-event-id="${occ.id}">
                    <div class="day-event-title">
                        <span>${escapeHtml(occ.title)}</span>
                        ${occ.recurrence !== 'none' ? '<span title="Recurring">↻</span>' : ''}
                    </div>
                    <div class="day-event-meta">
                        <span><i class="fa-regular fa-clock"></i> ${escapeHtml(formatEventTimeSpan(occ))}</span>
                        ${occ.location ? `<span><i class="fa-solid fa-location-dot"></i> ${escapeHtml(occ.location)}</span>` : ''}
                        ${occ.creator ? `<span>· ${escapeHtml(occ.creator.display_name)}</span>` : ''}
                    </div>
                </div>
            `).join('');
        }

        renderMonthView(canvas) {
            const year = this.viewDate.getFullYear();
            const month = this.viewDate.getMonth();
            const firstOfMonth = new Date(year, month, 1);
            const gridStart = new Date(firstOfMonth);
            gridStart.setDate(1 - firstOfMonth.getDay());

            const lastOfMonth = new Date(year, month + 1, 0);
            const totalDaysNeeded = firstOfMonth.getDay() + lastOfMonth.getDate();
            const numWeeks = Math.ceil(totalDaysNeeded / 7);
            const totalCells = numWeeks * 7;

            const gridEnd = new Date(gridStart);
            gridEnd.setDate(gridStart.getDate() + totalCells - 1);

            const filteredBase = this.getFilteredBaseEvents();
            const occurrences = expandEventsForRange(
                filteredBase,
                startOfDay(gridStart),
                endOfDay(gridEnd)
            );

            const today = new Date();
            let cellsHtml = '';

            for (let i = 0; i < totalCells; i++) {
                const cellDate = new Date(gridStart);
                cellDate.setDate(gridStart.getDate() + i);
                const dateIso = toDateInputValue(cellDate);

                const isOutside = cellDate.getMonth() !== month;
                const isToday = isSameDay(cellDate, today);
                const isSelected = isSameDay(cellDate, this.selectedDate);
                const isPastDay = this.isPastCalendarDay(cellDate);

                const dayOccs = occurrences.filter(occ => occurrenceOverlapsDay(occ, cellDate));
                const visibleOccs = dayOccs.slice(0, 3);
                const extraCount = dayOccs.length - visibleOccs.length;

                const pillsHtml = visibleOccs.map(occ => {
                    const timeStr = occ.all_day
                        ? ''
                        : (isSameDay(occ.occurrenceStart, cellDate) ? `<span class="pill-time">${formatShortTime(occ.occurrenceStart)}</span>` : '<span class="pill-time">↪</span>');
                    const recIcon = occ.recurrence && occ.recurrence !== 'none' ? ' ↻' : '';
                    return `
                        <div class="event-pill cat-${escapeHtml(occ.category)}" data-event-id="${occ.id}" title="${escapeHtml(occ.title)} (${escapeHtml(formatEventTimeSpan(occ))})">
                            ${timeStr}
                            <span class="pill-title">${escapeHtml(occ.title)}${recIcon}</span>
                        </div>
                    `;
                }).join('');

                const dotsHtml = dayOccs.slice(0, 4).map(occ =>
                    `<span class="m-dot cat-${escapeHtml(occ.category)}"></span>`
                ).join('');

                cellsHtml += `
                    <div class="day-cell ${isOutside ? 'outside' : ''} ${isToday ? 'today' : ''} ${isSelected ? 'selected' : ''}" data-date="${dateIso}">
                        <div class="day-cell-top">
                            <span class="day-num">${cellDate.getDate()}</span>
                            ${!isPastDay ? `
                                <button type="button" class="day-quick-add" data-quick-add="${dateIso}" title="Add event on ${dateIso}">
                                    <i class="fa-solid fa-plus"></i>
                                </button>
                            ` : ''}
                        </div>
                        <div class="day-pills">
                            ${pillsHtml}
                            ${extraCount > 0 ? `<div class="more-events-tag">+${extraCount} more</div>` : ''}
                        </div>
                        <div class="day-mobile-dots">${dotsHtml}</div>
                    </div>
                `;
            }

            // Inline selected-day schedule card shown below compact Month grid on phones
            const sel = this.selectedDate;
            const selectedDayOccs = expandEventsForRange(filteredBase, startOfDay(sel), endOfDay(sel))
                .filter(occ => occurrenceOverlapsDay(occ, sel));
            const selTitle = isSameDay(sel, today)
                ? `Today · ${SHORT_MONTHS[sel.getMonth()]} ${sel.getDate()}`
                : `${SHORT_DAYS[sel.getDay()]}, ${SHORT_MONTHS[sel.getMonth()]} ${sel.getDate()}`;

            canvas.innerHTML = `
                <div class="month-shell">
                    <div class="weekday-row">
                        ${SHORT_DAYS.map(d => `<div class="weekday-cell">${d}</div>`).join('')}
                    </div>
                    <div class="month-grid">
                        ${cellsHtml}
                    </div>
                </div>
                <div id="mobileInlineDayPanel" class="mobile-inline-day">
                    <div class="mobile-inline-day-head">
                        <h3>${escapeHtml(selTitle)}</h3>
                        ${!this.isPastCalendarDay(sel) ? `
                            <button type="button" class="btn btn-subtle btn-sm" id="mobileInlineAddBtn">
                                <i class="fa-solid fa-plus"></i> Add Plan
                            </button>
                        ` : ''}
                    </div>
                    <div class="day-timeline">
                        ${this.renderDayTimelineHtml(selectedDayOccs)}
                    </div>
                </div>
            `;

            canvas.querySelectorAll('.day-cell').forEach(cell => {
                cell.addEventListener('click', (e) => {
                    const pill = e.target.closest('.event-pill');
                    if (pill) {
                        e.stopPropagation();
                        this.openEventModal(Number(pill.dataset.eventId));
                        return;
                    }
                    const quickBtn = e.target.closest('.day-quick-add');
                    const clickedDate = parseLocalISO(`${cell.dataset.date}T00:00:00`);
                    this.selectedDate = clickedDate;
                    if (quickBtn) {
                        e.stopPropagation();
                        this.openEventModal(null, clickedDate);
                        return;
                    }
                    this.renderCalendarCanvas();
                    this.renderInspector();
                });

                cell.addEventListener('dblclick', () => {
                    const clickedDate = parseLocalISO(`${cell.dataset.date}T00:00:00`);
                    this.selectedDate = clickedDate;
                    if (this.isPastCalendarDay(clickedDate)) {
                        this.toast('Events can only be scheduled for today or future dates', 'info');
                        this.renderCalendarCanvas();
                        this.renderInspector();
                        return;
                    }
                    this.openEventModal(null, clickedDate);
                });
            });

            document.getElementById('mobileInlineAddBtn')?.addEventListener('click', () => {
                this.openEventModal(null, this.selectedDate);
            });
            canvas.querySelectorAll('#mobileInlineDayPanel .day-event-row').forEach(row => {
                row.addEventListener('click', () => this.openEventModal(Number(row.dataset.eventId)));
            });
        }

        renderWeekView(canvas) {
            const ws = this.getWeekStart(this.viewDate);
            const we = new Date(ws);
            we.setDate(ws.getDate() + 6);

            const occurrences = expandEventsForRange(
                this.getFilteredBaseEvents(),
                startOfDay(ws),
                endOfDay(we)
            );
            const today = new Date();

            let colsHtml = '';
            for (let i = 0; i < 7; i++) {
                const d = new Date(ws);
                d.setDate(ws.getDate() + i);
                const dateIso = toDateInputValue(d);
                const isToday = isSameDay(d, today);
                const dayOccs = occurrences.filter(occ => occurrenceOverlapsDay(occ, d));

                const cardsHtml = dayOccs.length === 0
                    ? `<div class="muted-empty">No plans</div>`
                    : dayOccs.map(occ => `
                        <div class="week-event-card cat-${escapeHtml(occ.category)}" data-event-id="${occ.id}">
                            <div class="week-card-time">${escapeHtml(occ.all_day ? 'All day' : formatReadableTime(occ.occurrenceStart))}</div>
                            <div class="week-card-title">${escapeHtml(occ.title)}</div>
                            <div class="week-card-meta">
                                ${this.activeCalendarId === 'all' ? `<span>${escapeHtml(occ.calendar_emoji)} ${escapeHtml(occ.calendar_name)}</span>` : ''}
                                ${occ.creator ? `<span>· ${escapeHtml(occ.creator.display_name)}</span>` : ''}
                            </div>
                        </div>
                    `).join('');

                colsHtml += `
                    <div class="week-col ${isToday ? 'today' : ''}">
                        <div class="week-col-head" data-select-date="${dateIso}">
                            <div>
                                <span class="week-col-dayname">${SHORT_DAYS[d.getDay()]}</span>
                                <span class="week-col-date">${SHORT_MONTHS[d.getMonth()]} ${d.getDate()}</span>
                            </div>
                            ${!this.isPastCalendarDay(d) ? `
                                <button type="button" class="icon-btn-sm" data-quick-add="${dateIso}" title="Add event">
                                    <i class="fa-solid fa-plus"></i>
                                </button>
                            ` : ''}
                        </div>
                        <div class="week-col-body">${cardsHtml}</div>
                    </div>
                `;
            }

            canvas.innerHTML = `<div class="week-grid">${colsHtml}</div>`;

            canvas.querySelectorAll('[data-quick-add]').forEach(btn => {
                btn.addEventListener('click', (e) => {
                    e.stopPropagation();
                    const dt = parseLocalISO(`${btn.dataset.quickAdd}T00:00:00`);
                    this.selectedDate = dt;
                    this.openEventModal(null, dt);
                });
            });

            canvas.querySelectorAll('[data-select-date]').forEach(head => {
                head.addEventListener('click', () => {
                    this.selectedDate = parseLocalISO(`${head.dataset.selectDate}T00:00:00`);
                    this.renderInspector();
                });
            });

            canvas.querySelectorAll('.week-event-card').forEach(card => {
                card.addEventListener('click', () => {
                    this.openEventModal(Number(card.dataset.eventId));
                });
            });
        }

        renderAgendaView(canvas) {
            const rangeStart = startOfDay(this.viewDate);
            const rangeEnd = new Date(rangeStart);
            rangeEnd.setDate(rangeStart.getDate() + 90);

            const occurrences = expandEventsForRange(
                this.getFilteredBaseEvents(),
                rangeStart,
                endOfDay(rangeEnd)
            );

            if (occurrences.length === 0) {
                canvas.innerHTML = `
                    <div class="empty-hero">
                        <div class="empty-hero-card">
                            <div class="empty-hero-icon">🌿</div>
                            <h2>Clear schedule ahead</h2>
                            <p>No events scheduled in the next 90 days matching your current view.</p>
                            <button type="button" class="btn btn-primary" id="agendaAddEventBtn">
                                <i class="fa-solid fa-plus"></i> Schedule Something Together
                            </button>
                        </div>
                    </div>
                `;
                document.getElementById('agendaAddEventBtn')?.addEventListener('click', () => this.openEventModal());
                return;
            }

            const groups = new Map();
            for (const occ of occurrences) {
                const key = toDateInputValue(occ.occurrenceStart);
                if (!groups.has(key)) groups.set(key, []);
                groups.get(key).push(occ);
            }

            const today = new Date();
            let html = '<div class="agenda-list">';
            for (const [dateKey, items] of groups.entries()) {
                const d = parseLocalISO(`${dateKey}T00:00:00`);
                const label = isSameDay(d, today)
                    ? `Today — ${SHORT_DAYS[d.getDay()]}, ${SHORT_MONTHS[d.getMonth()]} ${d.getDate()}`
                    : `${SHORT_DAYS[d.getDay()]}, ${MONTH_NAMES[d.getMonth()]} ${d.getDate()}, ${d.getFullYear()}`;

                html += `
                    <div class="agenda-day-group">
                        <div class="agenda-day-header">
                            <span>${escapeHtml(label)}</span>
                            ${!this.isPastCalendarDay(d) ? `<button type="button" class="text-btn" data-quick-add="${dateKey}">+ Add</button>` : ''}
                        </div>
                        ${items.map(occ => {
                            const cat = CATEGORY_META[occ.category] || CATEGORY_META.together;
                            return `
                                <div class="agenda-item" data-event-id="${occ.id}">
                                    <div class="agenda-time-col">${escapeHtml(formatEventTimeSpan(occ))}</div>
                                    <div class="agenda-main-col">
                                        <div class="agenda-title-row">
                                            <span class="dot cat-${escapeHtml(occ.category)}"></span>
                                            <span>${escapeHtml(occ.title)}</span>
                                        </div>
                                        <div class="agenda-sub-row">
                                            <span>${cat.icon} ${cat.label}</span>
                                            <span>${escapeHtml(occ.calendar_emoji)} ${escapeHtml(occ.calendar_name)}</span>
                                            ${occ.location ? `<span><i class="fa-solid fa-location-dot"></i> ${escapeHtml(occ.location)}</span>` : ''}
                                            ${occ.creator ? `<span>Added by ${escapeHtml(occ.creator.display_name)}</span>` : ''}
                                        </div>
                                    </div>
                                </div>
                            `;
                        }).join('')}
                    </div>
                `;
            }
            html += '</div>';
            canvas.innerHTML = html;

            canvas.querySelectorAll('.agenda-item').forEach(el => {
                el.addEventListener('click', () => this.openEventModal(Number(el.dataset.eventId)));
            });
            canvas.querySelectorAll('[data-quick-add]').forEach(btn => {
                btn.addEventListener('click', () => {
                    const dt = parseLocalISO(`${btn.dataset.quickAdd}T00:00:00`);
                    this.openEventModal(null, dt);
                });
            });
        }

        // ---------------------------------------------------------------------
        // Right Inspector: Selected Day + Shared Reminders + Upcoming
        // ---------------------------------------------------------------------

        renderInspector() {
            const today = new Date();
            const sel = this.selectedDate;
            document.getElementById('selectedDayEyebrow').textContent = isSameDay(sel, today) ? 'Today' : `${sel.getFullYear()}`;
            document.getElementById('selectedDayTitle').textContent = `${SHORT_DAYS[sel.getDay()]}, ${SHORT_MONTHS[sel.getMonth()]} ${sel.getDate()}`;
            const addSelBtn = document.getElementById('addOnSelectedDayBtn');
            if (addSelBtn) addSelBtn.hidden = this.isPastCalendarDay(sel);

            const dayOccs = expandEventsForRange(
                this.getFilteredBaseEvents(),
                startOfDay(sel),
                endOfDay(sel)
            ).filter(occ => occurrenceOverlapsDay(occ, sel));

            const dayContainer = document.getElementById('selectedDayEvents');
            dayContainer.innerHTML = this.renderDayTimelineHtml(dayOccs);
            dayContainer.querySelectorAll('.day-event-row').forEach(row => {
                row.addEventListener('click', () => this.openEventModal(Number(row.dataset.eventId)));
            });

            // Shared Quick Reminders
            this.populateCalendarSelect(document.getElementById('quickNoteCalSelect'));
            const filteredNotes = this.getFilteredNotes();
            const hasCompleted = filteredNotes.some(n => n.completed);
            const clearBtn = document.getElementById('clearCompletedNotesBtn');
            clearBtn.hidden = !hasCompleted || this.calendars.length === 0;

            const notesEl = document.getElementById('sharedNotesList');
            if (this.calendars.length === 0) {
                notesEl.innerHTML = `<div class="muted-empty">Create or join a calendar to share reminders.</div>`;
            } else if (filteredNotes.length === 0) {
                notesEl.innerHTML = `<div class="muted-empty">No shared reminders yet — jot one above!</div>`;
            } else {
                notesEl.innerHTML = filteredNotes.map(n => {
                    let dueStr = '';
                    if (n.due_at) {
                        const dt = parseLocalISO(n.due_at);
                        if (dt) {
                            const isOverdue = !n.completed && dt.getTime() < Date.now();
                            dueStr = `<span class="note-due-pill ${isOverdue ? 'overdue' : ''}"><i class="fa-regular fa-bell"></i> ${SHORT_MONTHS[dt.getMonth()]} ${dt.getDate()}, ${formatReadableTime(dt)}</span>`;
                        }
                    }
                    const calTag = this.activeCalendarId === 'all' ? `<span>${escapeHtml(n.calendar_emoji)} ${escapeHtml(n.calendar_name)}</span>` : '';
                    const who = n.completed && n.completed_by
                        ? `<span>✓ ${escapeHtml(n.completed_by.display_name)}</span>`
                        : (n.creator ? `<span>by ${escapeHtml(n.creator.display_name)}</span>` : '');

                    return `
                        <div class="note-item ${n.completed ? 'completed' : ''}" data-note-id="${n.id}">
                            <button type="button" class="note-check" data-toggle-note="${n.id}" aria-label="Toggle completed">
                                <i class="fa-solid fa-check"></i>
                            </button>
                            <div class="note-body">
                                <div class="note-text">${escapeHtml(n.text)}</div>
                                <div class="note-sub">${dueStr}${calTag}${who}</div>
                            </div>
                            <button type="button" class="note-del-btn" data-del-note="${n.id}" title="Delete reminder">
                                <i class="fa-solid fa-xmark"></i>
                            </button>
                        </div>
                    `;
                }).join('');

                notesEl.querySelectorAll('[data-toggle-note]').forEach(btn => {
                    btn.addEventListener('click', () => this.toggleNote(Number(btn.dataset.toggleNote)));
                });
                notesEl.querySelectorAll('[data-del-note]').forEach(btn => {
                    btn.addEventListener('click', () => this.deleteNote(Number(btn.dataset.delNote)));
                });
            }

            // Upcoming Plans
            const now = new Date();
            const horizon = new Date(now);
            horizon.setDate(now.getDate() + 60);
            const upcomingOccs = expandEventsForRange(this.getFilteredBaseEvents(), now, horizon)
                .filter(occ => occ.occurrenceEnd >= now)
                .slice(0, 6);

            const upEl = document.getElementById('upcomingList');
            if (upcomingOccs.length === 0) {
                upEl.innerHTML = `<div class="muted-empty">No upcoming events scheduled.</div>`;
            } else {
                upEl.innerHTML = upcomingOccs.map(occ => {
                    const d = occ.occurrenceStart;
                    return `
                        <div class="upcoming-item" data-jump-date="${toDateInputValue(d)}" data-event-id="${occ.id}">
                            <div class="upcoming-date-badge">
                                <small>${SHORT_MONTHS[d.getMonth()]}</small>
                                <strong>${d.getDate()}</strong>
                            </div>
                            <div class="upcoming-info">
                                <div class="upcoming-title">${escapeHtml(occ.title)}</div>
                                <div class="upcoming-when">${escapeHtml(this.describeRelativeDate(d, occ.all_day))}</div>
                            </div>
                        </div>
                    `;
                }).join('');

                upEl.querySelectorAll('.upcoming-item').forEach(item => {
                    item.addEventListener('click', () => {
                        const target = parseLocalISO(`${item.dataset.jumpDate}T00:00:00`);
                        if (target) {
                            this.viewDate = new Date(target);
                            this.selectedDate = new Date(target);
                            this.renderEverything();
                        }
                        this.openEventModal(Number(item.dataset.eventId));
                    });
                });
            }
        }

        describeRelativeDate(d, allDay) {
            const now = new Date();
            const tomorrow = new Date(now);
            tomorrow.setDate(now.getDate() + 1);
            const timePart = allDay ? 'All day' : formatReadableTime(d);

            if (isSameDay(d, now)) return `Today · ${timePart}`;
            if (isSameDay(d, tomorrow)) return `Tomorrow · ${timePart}`;
            return `${SHORT_DAYS[d.getDay()]}, ${SHORT_MONTHS[d.getMonth()]} ${d.getDate()} · ${timePart}`;
        }

        // ---------------------------------------------------------------------
        // Calendar CRUD, Native Share, Join & Member Management
        // ---------------------------------------------------------------------

        openCalendarModal(editCal = null) {
            const isEdit = Boolean(editCal);
            document.getElementById('calendarModalTitle').textContent = isEdit ? 'Calendar Settings' : 'Create Shared Calendar';
            document.getElementById('calFormSubmitBtn').textContent = isEdit ? 'Save Changes' : 'Create Calendar';
            document.getElementById('calFormId').value = isEdit ? String(editCal.id) : '';
            document.getElementById('calFormName').value = isEdit ? editCal.name : '';
            document.getElementById('calFormDesc').value = isEdit ? (editCal.description || '') : '';

            const targetEmoji = isEdit ? editCal.emoji : '💑';
            document.querySelectorAll('#calEmojiPicker .emoji-opt').forEach(b => {
                b.classList.toggle('selected', b.dataset.emoji === targetEmoji);
            });

            const targetColor = isEdit ? editCal.color : '#C86D51';
            document.querySelectorAll('#calColorSwatches .swatch').forEach(b => {
                b.classList.toggle('selected', b.dataset.color === targetColor);
            });

            const extras = document.getElementById('calSettingsExtras');
            if (isEdit) {
                extras.hidden = false;
                document.getElementById('exportIcsLink').href = `/api/calendars/${editCal.id}/export.ics`;
                document.getElementById('regenCodeBtn').hidden = !editCal.is_owner;
                document.getElementById('deleteCalBtn').hidden = !editCal.is_owner;
                document.getElementById('leaveCalBtn').hidden = editCal.is_owner && editCal.members_count <= 1;
                document.getElementById('calFormSubmitBtn').hidden = !editCal.is_owner;
            } else {
                extras.hidden = true;
                document.getElementById('calFormSubmitBtn').hidden = false;
            }

            this.openModal('calendarModal');
        }

        async handleCalendarFormSubmit(e) {
            e.preventDefault();
            const idVal = document.getElementById('calFormId').value;
            const name = document.getElementById('calFormName').value.trim();
            const description = document.getElementById('calFormDesc').value.trim();
            const emoji = document.querySelector('#calEmojiPicker .emoji-opt.selected')?.dataset.emoji || '💑';
            const color = document.querySelector('#calColorSwatches .swatch.selected')?.dataset.color || '#C86D51';
            const btn = document.getElementById('calFormSubmitBtn');

            await this.runLocked('calendar_form', btn, idVal ? 'Saving...' : 'Creating...', async () => {
                try {
                    if (idVal) {
                        const updated = await this.api(`/api/calendars/${idVal}`, {
                            method: 'PATCH',
                            body: { name, description, emoji, color },
                        });
                        const idx = this.calendars.findIndex(c => c.id === updated.id);
                        if (idx >= 0) this.calendars[idx] = updated;
                        this.closeModal('calendarModal');
                        this.saveOfflineSnapshot();
                        this.renderEverything();
                        this.toast('Calendar updated', 'success');
                        this.refreshAllData().catch(() => {});
                    } else {
                        const created = await this.api('/api/calendars', {
                            method: 'POST',
                            body: { name, description, emoji, color },
                        });
                        const existingIdx = this.calendars.findIndex(c => c.id === created.id);
                        if (existingIdx >= 0) this.calendars[existingIdx] = created;
                        else this.calendars.push(created);
                        this.activeCalendarId = created.id;
                        this.closeModal('calendarModal');
                        if (this.socket) this.socket.emit('sync_rooms');
                        this.saveOfflineSnapshot();
                        this.renderEverything();
                        this.toast(`Created "${created.name}" — share code ${created.formatted_share_code}`, 'success');
                    }
                } catch (err) {
                    this.toast(err.message, 'error');
                }
            });
        }

        async handleRegenerateCode() {
            const cal = this.getActiveCalendar();
            if (!cal) return;
            const ok = await this.confirmDialog(
                'Generate New Share Code?',
                'The previous 8-character code and invite link will stop working for new invites. Current members stay connected.'
            );
            if (!ok) return;

            const btn = document.getElementById('regenCodeBtn');
            await this.runLocked('regen_code', btn, 'Generating...', async () => {
                try {
                    const updated = await this.api(`/api/calendars/${cal.id}/regenerate-code`, { method: 'POST' });
                    const idx = this.calendars.findIndex(c => c.id === updated.id);
                    if (idx >= 0) this.calendars[idx] = updated;
                    this.saveOfflineSnapshot();
                    this.renderEverything();
                    this.toast(`New share code: ${updated.formatted_share_code}`, 'success');
                } catch (err) {
                    this.toast(err.message, 'error');
                }
            });
        }

        async handleDeleteCalendar() {
            const cal = this.getActiveCalendar();
            if (!cal) return;
            const ok = await this.confirmDialog(
                `Delete "${cal.name}"?`,
                'This permanently deletes the calendar, its events, and shared reminders for all members.'
            );
            if (!ok) return;

            const btn = document.getElementById('deleteCalBtn');
            await this.runLocked('delete_cal', btn, 'Deleting...', async () => {
                try {
                    await this.api(`/api/calendars/${cal.id}`, { method: 'DELETE' });
                    this.closeModal('calendarModal');
                    await this.refreshAllData();
                    if (this.socket) this.socket.emit('sync_rooms');
                    this.toast(`Deleted "${cal.name}"`, 'info');
                } catch (err) {
                    this.toast(err.message, 'error');
                }
            });
        }

        async handleLeaveCalendar() {
            const cal = this.getActiveCalendar();
            if (!cal) return;
            const ok = await this.confirmDialog(
                `Leave "${cal.name}"?`,
                cal.is_owner
                    ? 'Ownership will automatically transfer to your partner and this calendar will be removed from your account.'
                    : 'This calendar will be removed from your workspace, while remaining intact for your partner.'
            );
            if (!ok) return;

            const btn = document.getElementById('leaveCalBtn');
            await this.runLocked('leave_cal', btn, 'Leaving...', async () => {
                try {
                    await this.api(`/api/calendars/${cal.id}/leave`, { method: 'DELETE' });
                    this.closeModal('calendarModal');
                    await this.refreshAllData();
                    if (this.socket) this.socket.emit('sync_rooms');
                    this.toast(`Left "${cal.name}"`, 'info');
                } catch (err) {
                    this.toast(err.message, 'error');
                }
            });
        }

        openJoinModal(prefillCode = '') {
            const input = document.getElementById('joinCodeInput');
            input.value = prefillCode;
            document.getElementById('joinPreviewBox').hidden = true;
            this.openModal('joinModal');
            if (prefillCode) {
                this.previewJoinCode(prefillCode);
            }
        }

        async previewJoinCode(rawCode) {
            const clean = (rawCode || '').replace(/[^a-zA-Z0-9]/g, '').toUpperCase();
            const box = document.getElementById('joinPreviewBox');
            if (clean.length < 6) {
                box.hidden = true;
                return;
            }
            try {
                const info = await this.api(`/api/calendars/preview/${encodeURIComponent(clean)}`);
                box.innerHTML = `
                    <span class="join-preview-emoji">${escapeHtml(info.emoji)}</span>
                    <div>
                        <strong>${escapeHtml(info.name)}</strong>
                        <div class="field-hint">Created by ${escapeHtml(info.owner_name)} · ${info.members_count} ${info.members_count === 1 ? 'member' : 'members'}${info.already_member ? ' (Already joined)' : ''}</div>
                    </div>
                `;
                box.hidden = false;
            } catch {
                box.hidden = true;
            }
        }

        async handleJoinSubmit(e) {
            e.preventDefault();
            const code = document.getElementById('joinCodeInput').value.trim();
            if (!code) return;
            const btn = document.getElementById('joinSubmitBtn');

            await this.runLocked('join_cal', btn, 'Joining...', async () => {
                try {
                    const res = await this.api('/api/calendars/join', {
                        method: 'POST',
                        body: { share_code: code },
                    });
                    this.closeModal('joinModal');
                    this.activeCalendarId = res.calendar.id;
                    await this.refreshAllData();
                    if (this.socket) this.socket.emit('sync_rooms');
                    this.toast(res.message, 'success');
                } catch (err) {
                    this.toast(err.message, 'error');
                }
            });
        }

        openShareModal() {
            const cal = this.getActiveCalendar();
            if (!cal) return;

            document.getElementById('shareModalTitle').textContent = `Share "${cal.name}"`;
            document.getElementById('modalShareCode').textContent = cal.formatted_share_code;
            const inviteUrl = `${window.location.origin}/join/${cal.share_code}`;
            document.getElementById('modalInviteLink').value = inviteUrl;

            const nativeBtn = document.getElementById('nativeShareBtn');
            if (nativeBtn) {
                nativeBtn.hidden = typeof navigator.share !== 'function';
            }

            const onlineSet = this.presenceByCal[cal.id] || new Set();
            const listEl = document.getElementById('modalMembersList');
            listEl.innerHTML = (cal.members || []).map(m => {
                const isOnline = onlineSet.has(m.id) || m.id === this.user?.id;
                const isMe = m.id === this.user?.id;
                const canManage = cal.is_owner && !isMe;

                return `
                    <div class="modal-member-row">
                        <div class="modal-member-left">
                            <span class="avatar" style="background:${escapeHtml(m.avatar_color)}">
                                ${escapeHtml(initialsOf(m.display_name))}
                                ${isOnline ? '<span class="presence-dot"></span>' : ''}
                            </span>
                            <div>
                                <strong style="font-size:0.88rem">${escapeHtml(m.display_name)}${isMe ? ' (You)' : ''}</strong>
                                <div class="field-hint">@${escapeHtml(m.username)} · ${m.is_owner ? 'Owner' : 'Partner'}</div>
                            </div>
                        </div>
                        ${canManage ? `
                            <div class="modal-member-actions">
                                <button type="button" class="btn btn-subtle btn-sm" data-make-owner="${m.id}" data-member-name="${escapeHtml(m.display_name)}" title="Make Owner">
                                    <i class="fa-solid fa-crown"></i>
                                </button>
                                <button type="button" class="btn btn-danger-outline btn-sm" data-remove-member="${m.id}" data-member-name="${escapeHtml(m.display_name)}" title="Remove Member">
                                    <i class="fa-solid fa-user-minus"></i>
                                </button>
                            </div>
                        ` : ''}
                    </div>
                `;
            }).join('');

            listEl.querySelectorAll('[data-make-owner]').forEach(btn => {
                btn.addEventListener('click', async () => {
                    const targetId = Number(btn.dataset.makeOwner);
                    const name = btn.dataset.memberName;
                    const ok = await this.confirmDialog('Transfer Ownership?', `Make ${name} the owner of "${cal.name}"?`);
                    if (!ok) return;
                    try {
                        await this.api(`/api/calendars/${cal.id}/transfer-ownership`, {
                            method: 'POST',
                            body: { new_owner_id: targetId },
                        });
                        await this.refreshAllData();
                        this.openShareModal();
                        this.toast(`Transferred ownership to ${name}`, 'success');
                    } catch (err) {
                        this.toast(err.message, 'error');
                    }
                });
            });

            listEl.querySelectorAll('[data-remove-member]').forEach(btn => {
                btn.addEventListener('click', async () => {
                    const targetId = Number(btn.dataset.removeMember);
                    const name = btn.dataset.memberName;
                    const ok = await this.confirmDialog('Remove Member?', `Remove ${name} from "${cal.name}"?`);
                    if (!ok) return;
                    try {
                        await this.api(`/api/calendars/${cal.id}/members/${targetId}`, { method: 'DELETE' });
                        await this.refreshAllData();
                        this.openShareModal();
                        this.toast(`Removed ${name}`, 'info');
                    } catch (err) {
                        this.toast(err.message, 'error');
                    }
                });
            });

            this.openModal('shareModal');
        }

        async handleNativeShare() {
            const cal = this.getActiveCalendar();
            if (!cal || typeof navigator.share !== 'function') return;
            const inviteUrl = `${window.location.origin}/join/${cal.share_code}`;
            try {
                await navigator.share({
                    title: `Join "${cal.name}" on Calindar`,
                    text: `Join our shared calendar "${cal.name}" on Calindar! Share code: ${cal.formatted_share_code}`,
                    url: inviteUrl,
                });
            } catch {
                // User dismissed native share sheet
            }
        }

        // ---------------------------------------------------------------------
        // Event Create / Edit / Delete
        // ---------------------------------------------------------------------

        populateCalendarSelect(selectEl, preferredCalId = null) {
            if (!selectEl) return;
            const currentVal = preferredCalId || (this.activeCalendarId !== 'all' ? this.activeCalendarId : this.calendars[0]?.id);
            selectEl.innerHTML = this.calendars.map(c =>
                `<option value="${c.id}" ${c.id === Number(currentVal) ? 'selected' : ''}>${escapeHtml(c.emoji)} ${escapeHtml(c.name)}</option>`
            ).join('');
        }

        openEventModal(eventId = null, defaultDate = null) {
            if (this.calendars.length === 0) {
                this.openCalendarModal();
                return;
            }

            const existing = eventId ? this.events.find(e => e.id === eventId) : null;
            const isEdit = Boolean(existing);

            document.getElementById('eventModalTitle').textContent = isEdit ? 'Edit Event' : 'New Event';
            document.getElementById('eventSubmitBtn').textContent = isEdit ? 'Save Changes' : 'Add Event';
            document.getElementById('deleteEventBtn').hidden = !isEdit;
            document.getElementById('eventFormId').value = isEdit ? String(existing.id) : '';

            this.populateCalendarSelect(
                document.getElementById('eventCalendarSelect'),
                isEdit ? existing.calendar_id : null
            );

            const now = new Date();
            const candidateDate = defaultDate || this.selectedDate || now;
            const safeFutureDate = this.isPastCalendarDay(candidateDate) ? new Date(now) : new Date(candidateDate);

            if (isEdit) {
                const st = parseLocalISO(existing.start_time);
                const et = parseLocalISO(existing.end_time);
                this._editingOriginalStartIso = existing.start_time;
                this._editingOriginalAllDay = Boolean(existing.all_day);

                document.getElementById('eventTitleInput').value = existing.title;
                document.getElementById('eventCategorySelect').value = existing.category || 'together';
                document.getElementById('eventAllDayCheck').checked = Boolean(existing.all_day);
                document.getElementById('eventStartDate').value = toDateInputValue(st);
                document.getElementById('eventStartTime').value = toTimeInputValue(st);
                document.getElementById('eventEndDate').value = toDateInputValue(et);
                document.getElementById('eventEndTime').value = toTimeInputValue(et);
                document.getElementById('eventRecurrenceSelect').value = existing.recurrence || 'none';
                document.getElementById('eventRecurrenceUntil').value = existing.recurrence_until
                    ? toDateInputValue(parseLocalISO(existing.recurrence_until))
                    : '';
                const rawRem = (existing.reminder_minutes !== null && existing.reminder_minutes !== undefined)
                    ? String(existing.reminder_minutes)
                    : '15';
                const remSel = document.getElementById('eventReminderSelect');
                remSel.value = [...remSel.options].some(o => o.value === rawRem) ? rawRem : '15';
                const alarmChk = document.getElementById('eventAlarmModeCheck');
                if (alarmChk) {
                    alarmChk.checked = existing.alarm_mode !== undefined ? Boolean(existing.alarm_mode) : (Number(rawRem) >= 0);
                }
                document.getElementById('eventLocationInput').value = existing.location || '';
                document.getElementById('eventDescInput').value = existing.description || '';

                const attr = document.getElementById('eventMetaAttribution');
                if (existing.creator) {
                    attr.innerHTML = `<i class="fa-regular fa-user"></i> Scheduled by <strong>${escapeHtml(existing.creator.display_name)}</strong>`;
                    attr.hidden = false;
                } else {
                    attr.hidden = true;
                }
            } else {
                this._editingOriginalStartIso = null;
                this._editingOriginalAllDay = null;

                document.getElementById('eventTitleInput').value = '';
                document.getElementById('eventCategorySelect').value = 'together';
                document.getElementById('eventAllDayCheck').checked = false;

                let defaultStartDt;
                if (isSameDay(safeFutureDate, now)) {
                    // Round (now + 20 min) up to the next clean 15-minute slot; rolls smoothly to tomorrow after 11:40 PM!
                    const quarterMs = 15 * 60000;
                    defaultStartDt = new Date(Math.ceil((now.getTime() + 20 * 60000) / quarterMs) * quarterMs);
                } else {
                    defaultStartDt = new Date(
                        safeFutureDate.getFullYear(),
                        safeFutureDate.getMonth(),
                        safeFutureDate.getDate(),
                        9,
                        0,
                        0,
                        0
                    );
                }
                const defaultEndDt = new Date(defaultStartDt.getTime() + 60 * 60000);

                document.getElementById('eventStartDate').value = toDateInputValue(defaultStartDt);
                document.getElementById('eventStartTime').value = toTimeInputValue(defaultStartDt);
                document.getElementById('eventEndDate').value = toDateInputValue(defaultEndDt);
                document.getElementById('eventEndTime').value = toTimeInputValue(defaultEndDt);
                document.getElementById('eventRecurrenceSelect').value = 'none';
                document.getElementById('eventRecurrenceUntil').value = '';
                document.getElementById('eventReminderSelect').value = '15';
                const alarmChk = document.getElementById('eventAlarmModeCheck');
                if (alarmChk) alarmChk.checked = true;
                document.getElementById('eventLocationInput').value = '';
                document.getElementById('eventDescInput').value = '';
                document.getElementById('eventMetaAttribution').hidden = true;
            }

            this.syncEventFormControls();
            this.openModal('eventModal');
        }

        syncEventFormControls(changedField = '') {
            const allDay = document.getElementById('eventAllDayCheck').checked;
            document.getElementById('eventStartTime').hidden = allDay;
            document.getElementById('eventEndTime').hidden = allDay;

            const rec = document.getElementById('eventRecurrenceSelect').value;
            document.getElementById('recurrenceUntilField').hidden = rec === 'none';

            this.syncEventDateBounds(changedField);
            this.syncAvailableReminderOptions();
            this.updateReminderPreviewHint();
        }

        syncEventDateBounds(changedField = '') {
            const startDateInput = document.getElementById('eventStartDate');
            const endDateInput = document.getElementById('eventEndDate');
            const startTimeInput = document.getElementById('eventStartTime');
            const endTimeInput = document.getElementById('eventEndTime');
            const untilInput = document.getElementById('eventRecurrenceUntil');
            const allDay = document.getElementById('eventAllDayCheck')?.checked;
            const isEdit = Boolean(document.getElementById('eventFormId')?.value);
            if (!startDateInput || !endDateInput || !startTimeInput || !endTimeInput) return;

            const now = new Date();
            const todayIso = toDateInputValue(now);

            if (!isEdit) {
                startDateInput.min = todayIso;
                if (startDateInput.value && startDateInput.value < todayIso) {
                    startDateInput.value = todayIso;
                }
            } else if (this._editingOriginalStartIso) {
                const origDateIso = toDateInputValue(parseLocalISO(this._editingOriginalStartIso));
                startDateInput.min = origDateIso < todayIso ? origDateIso : todayIso;
            }

            const sDate = startDateInput.value || todayIso;
            endDateInput.min = sDate;
            if (endDateInput.value < sDate) {
                endDateInput.value = sDate;
            }

            if (untilInput) {
                untilInput.min = sDate > todayIso ? sDate : todayIso;
                if (untilInput.value && untilInput.value < untilInput.min) {
                    untilInput.value = untilInput.min;
                }
            }

            if (!allDay && (changedField === 'start' || endDateInput.value === sDate)) {
                const sDt = parseLocalISO(`${sDate}T${startTimeInput.value || '09:00'}:00`);
                const eDt = parseLocalISO(`${endDateInput.value}T${endTimeInput.value || '10:00'}:00`);
                if (sDt && eDt && eDt <= sDt) {
                    const bumpedEnd = new Date(sDt.getTime() + 60 * 60000);
                    endDateInput.value = toDateInputValue(bumpedEnd);
                    endTimeInput.value = toTimeInputValue(bumpedEnd);
                }
            }
        }

        syncAvailableReminderOptions() {
            const remSel = document.getElementById('eventReminderSelect');
            if (!remSel) return;

            const allDay = document.getElementById('eventAllDayCheck')?.checked;
            const rec = document.getElementById('eventRecurrenceSelect')?.value || 'none';
            const startDate = document.getElementById('eventStartDate')?.value;
            const startTime = document.getElementById('eventStartTime')?.value || '09:00';
            const isEdit = Boolean(document.getElementById('eventFormId')?.value);

            for (const opt of remSel.options) {
                if (!opt.dataset.baseLabel) {
                    opt.dataset.baseLabel = opt.textContent;
                }
            }

            if (!startDate || rec !== 'none') {
                for (const opt of remSel.options) {
                    opt.disabled = false;
                    opt.textContent = opt.dataset.baseLabel;
                }
                return;
            }

            const now = new Date();
            const todayIso = toDateInputValue(now);

            if (allDay && startDate === todayIso) {
                for (const opt of remSel.options) {
                    const val = Number(opt.value);
                    opt.disabled = val >= 0;
                    opt.textContent = val >= 0 ? `${opt.dataset.baseLabel} (today already started)` : opt.dataset.baseLabel;
                }
                if (Number(remSel.value) >= 0) {
                    remSel.value = '-1';
                }
                return;
            }

            const startIso = allDay ? `${startDate}T00:00:00` : `${startDate}T${startTime}:00`;
            const startDt = parseLocalISO(startIso);
            if (!startDt || isNaN(startDt.getTime())) return;

            const minsUntilStart = (startDt.getTime() - now.getTime()) / 60000;
            if (isEdit && minsUntilStart < 0) {
                // Historic event open for viewing/notes edit: leave dropdown as-is
                for (const opt of remSel.options) {
                    opt.disabled = false;
                    opt.textContent = opt.dataset.baseLabel;
                }
                return;
            }

            let selectedDisabled = false;
            for (const opt of remSel.options) {
                const val = Number(opt.value);
                const passed = val > 0 && minsUntilStart >= 0 && val > minsUntilStart + 0.4;
                opt.disabled = passed;
                opt.textContent = passed ? `${opt.dataset.baseLabel} (time passed)` : opt.dataset.baseLabel;
                if (opt.selected && passed) {
                    selectedDisabled = true;
                }
            }

            if (selectedDisabled) {
                // Step down to the largest valid reminder lead-time that is still in the future
                let bestVal = '0';
                for (const opt of remSel.options) {
                    const val = Number(opt.value);
                    if (!opt.disabled && val >= 0 && val >= Number(bestVal)) {
                        bestVal = opt.value;
                    }
                }
                remSel.value = bestVal;
            }
        }

        updateReminderPreviewHint() {
            const hint = document.getElementById('reminderPreviewHint');
            if (!hint) return;

            const allDay = document.getElementById('eventAllDayCheck')?.checked;
            const startDate = document.getElementById('eventStartDate')?.value;
            const startTime = document.getElementById('eventStartTime')?.value || '09:00';
            const rec = document.getElementById('eventRecurrenceSelect')?.value || 'none';
            const reminderMinutes = Number(document.getElementById('eventReminderSelect')?.value ?? 15);
            const alarmRow = document.getElementById('eventAlarmModeRow');
            if (alarmRow) {
                alarmRow.hidden = reminderMinutes < 0;
            }
            this.updateEventAlarmDeviceNotice();
            const alarmEnabled = Boolean(document.getElementById('eventAlarmModeCheck')?.checked);
            const now = new Date();

            if (allDay && rec === 'none' && startDate === toDateInputValue(now) && reminderMinutes < 0) {
                hint.textContent = '🔕 All-day event is for today — choose tomorrow or later for an advance alert.';
                hint.classList.add('muted');
                return;
            }

            if (reminderMinutes < 0) {
                hint.textContent = '🔕 No notification will be sent for this event.';
                hint.classList.add('muted');
                return;
            }

            hint.classList.remove('muted');
            if (!startDate) {
                hint.textContent = '';
                return;
            }

            const startIso = allDay ? `${startDate}T00:00:00` : `${startDate}T${startTime}:00`;
            const startDt = parseLocalISO(startIso);
            if (!startDt || isNaN(startDt.getTime())) {
                hint.textContent = '';
                return;
            }

            const alertDt = new Date(startDt.getTime() - reminderMinutes * 60000);

            if (rec === 'none' && !allDay && startDt.getTime() < now.getTime() - 5000) {
                hint.textContent = '⚠️ Start time is in the past — please pick a future date and time.';
                return;
            }

            if (rec === 'none' && alertDt.getTime() <= now.getTime()) {
                hint.textContent = `${alarmEnabled ? '⏰ Phone alarm' : '🔔 Alert'} will ring right at event start!`;
                return;
            }

            hint.textContent = `${alarmEnabled ? '⏰ Phone alarm' : '🔔 Alert'} will ring ${this.describeRelativeDate(alertDt, false)}`;
        }

        async handleEventSubmit(e) {
            e.preventDefault();
            if (this.pendingLocks.has('event_form')) return;

            const idVal = document.getElementById('eventFormId').value;
            const isEdit = Boolean(idVal);
            const title = document.getElementById('eventTitleInput').value.trim();
            const calendar_id = Number(document.getElementById('eventCalendarSelect').value);
            const category = document.getElementById('eventCategorySelect').value;
            const all_day = document.getElementById('eventAllDayCheck').checked;
            const startDate = document.getElementById('eventStartDate').value;
            const endDate = document.getElementById('eventEndDate').value;
            const startTime = document.getElementById('eventStartTime').value || '09:00';
            const endTime = document.getElementById('eventEndTime').value || '10:00';
            const recurrence = document.getElementById('eventRecurrenceSelect').value;
            const recurrenceUntilRaw = document.getElementById('eventRecurrenceUntil').value;
            const reminder_minutes = Number(document.getElementById('eventReminderSelect').value);
            const alarm_mode = reminder_minutes >= 0 && Boolean(document.getElementById('eventAlarmModeCheck')?.checked);
            const location = document.getElementById('eventLocationInput').value.trim();
            const description = document.getElementById('eventDescInput').value.trim();

            const start_time = all_day ? `${startDate}T00:00:00` : `${startDate}T${startTime}:00`;
            const end_time = all_day ? `${endDate}T23:59:59` : `${endDate}T${endTime}:00`;
            const startDt = parseLocalISO(start_time);
            const endDt = parseLocalISO(end_time);
            const now = new Date();
            const todayIso = toDateInputValue(now);

            const startChanged = !isEdit
                || start_time !== this._editingOriginalStartIso
                || all_day !== this._editingOriginalAllDay;

            if (all_day) {
                if (endDt < startDt) {
                    this.toast('End date must be on or after start date', 'error');
                    return;
                }
                if (startChanged && startDate < todayIso) {
                    this.toast('Events cannot be scheduled on a past date — choose today or a future date', 'error');
                    return;
                }
            } else {
                if (endDt <= startDt) {
                    this.toast('End time must be after start time', 'error');
                    return;
                }
                if (startChanged && startDt.getTime() < now.getTime() - 5000) {
                    this.toast('Events can only be scheduled in the future — please choose a future start time', 'error');
                    return;
                }
                if (
                    startChanged &&
                    recurrence === 'none' &&
                    reminder_minutes > 0 &&
                    (startDt.getTime() - reminder_minutes * 60000) < now.getTime() - 30000
                ) {
                    this.toast('Selected Reminder Alert time has already passed — choose a shorter reminder', 'error');
                    return;
                }
            }

            if (recurrence !== 'none' && recurrenceUntilRaw) {
                if (recurrenceUntilRaw < startDate) {
                    this.toast('Repeat-until date must be on or after the event start date', 'error');
                    return;
                }
                if (recurrenceUntilRaw < todayIso) {
                    this.toast('Repeat-until date must be in the future', 'error');
                    return;
                }
            }

            const body = {
                title,
                calendar_id,
                category,
                all_day,
                start_time,
                end_time,
                recurrence,
                recurrence_until: (recurrence !== 'none' && recurrenceUntilRaw) ? `${recurrenceUntilRaw}T23:59:59` : null,
                reminder_minutes,
                alarm_mode,
                tz_offset_minutes: startDt.getTimezoneOffset(),
                location,
                description,
            };

            const calObj = this.calendars.find(c => c.id === calendar_id);
            const submitBtn = document.getElementById('eventSubmitBtn');

            // Unlock audio & request push permission SYNCHRONOUSLY inside the user's Save tap gesture
            // so this phone actually subscribes to lock-screen Web Push instead of silently skipping!
            this.unlockAudioOnUserGesture();
            if (
                reminder_minutes >= 0 &&
                !this.pushSubscribedOnDevice &&
                localStorage.getItem('calindar_notif_muted') !== '1' &&
                !(this.isIosDevice() && !this.isStandaloneMode()) &&
                ('Notification' in window) &&
                Notification.permission !== 'denied'
            ) {
                // Request permission immediately before any network await so mobile browsers honor the user gesture
                if (Notification.permission === 'default') {
                    try {
                        await Notification.requestPermission();
                    } catch {
                        // ignore
                    }
                }
                if (Notification.permission === 'granted') {
                    this.enablePushOnThisDevice({ silentIfUnsupported: true }).catch(() => {});
                }
            }

            await this.runLocked('event_form', submitBtn, isEdit ? 'Saving...' : 'Scheduling...', async () => {
                if (isEdit) {
                    const numId = Number(idVal);
                    const prevSnapshot = this.events.find(ev => ev.id === numId);
                    if (prevSnapshot) {
                        this.upsertEventLocal({
                            ...prevSnapshot,
                            ...body,
                            calendar_name: calObj?.name || prevSnapshot.calendar_name,
                            calendar_color: calObj?.color || prevSnapshot.calendar_color,
                            calendar_emoji: calObj?.emoji || prevSnapshot.calendar_emoji,
                        });
                    }
                    this.closeModal('eventModal');

                    try {
                        const updated = await this.api(`/api/events/${numId}`, { method: 'PUT', body });
                        this.knownEventIds.add(updated.id);
                        this.upsertEventLocal(updated);
                        this.toast('Event updated', 'success');
                    } catch (err) {
                        if (prevSnapshot) this.upsertEventLocal(prevSnapshot);
                        this.openModal('eventModal');
                        this.toast(err.message, 'error');
                        return;
                    }
                } else {
                    const tempId = this._tempIdCounter--;
                    const optimisticEvent = {
                        id: tempId,
                        _optimistic: true,
                        calendar_id,
                        created_by_id: this.user?.id || null,
                        calendar_name: calObj?.name || '',
                        calendar_color: calObj?.color || '#C86D51',
                        calendar_emoji: calObj?.emoji || '💑',
                        title,
                        description,
                        location,
                        category,
                        start_time,
                        end_time,
                        all_day,
                        recurrence,
                        recurrence_until: body.recurrence_until,
                        reminder_minutes,
                        alarm_mode,
                        tz_offset_minutes: body.tz_offset_minutes,
                        creator: this.user ? {
                            id: this.user.id,
                            username: this.user.username,
                            display_name: this.user.display_name,
                            avatar_color: this.user.avatar_color,
                        } : null,
                    };

                    // Close modal & paint event onto calendar IMMEDIATELY (0ms perceived delay, impossible to double-click!)
                    this.upsertEventLocal(optimisticEvent);
                    this.closeModal('eventModal');
                    this.toast('Event scheduled!', 'success');

                    try {
                        const created = await this.api('/api/events', { method: 'POST', body });
                        this.knownEventIds.add(created.id);
                        this.events = this.events.filter(ev => ev.id !== tempId);
                        this.upsertEventLocal(created);
                    } catch (err) {
                        this.removeEventLocal(tempId);
                        this.openModal('eventModal');
                        this.toast(err.message, 'error');
                        return;
                    }
                }

                // Arm locked-screen hardware audio bridge if this event's alarm is within the next 90 minutes
                this.syncLockedScreenAudioStandby();
            });
        }

        async handleDeleteEvent() {
            const idVal = Number(document.getElementById('eventFormId').value);
            if (!idVal || this.pendingLocks.has('event_delete')) return;
            const ev = this.events.find(e => e.id === idVal);
            const ok = await this.confirmDialog(
                'Delete Event?',
                `Remove "${ev ? ev.title : 'this event'}" from the shared calendar?`
            );
            if (!ok) return;

            const delBtn = document.getElementById('deleteEventBtn');
            await this.runLocked('event_delete', delBtn, 'Deleting...', async () => {
                this.optimisticDeletedEventIds.add(idVal);
                this.removeEventLocal(idVal);
                this.closeModal('eventModal');

                try {
                    await this.api(`/api/events/${idVal}`, { method: 'DELETE' });
                    this.toast('Event deleted', 'info');
                } catch (err) {
                    this.optimisticDeletedEventIds.delete(idVal);
                    if (ev) this.upsertEventLocal(ev);
                    this.toast(err.message, 'error');
                } finally {
                    this.optimisticDeletedEventIds.delete(idVal);
                }
            });
        }

        // ---------------------------------------------------------------------
        // Shared Quick Reminders (Notes)
        // ---------------------------------------------------------------------

        async handleAddNote(e) {
            e.preventDefault();
            if (this.pendingLocks.has('note_add')) return;
            if (this.calendars.length === 0) {
                this.toast('Create or join a calendar first', 'error');
                return;
            }
            const input = document.getElementById('quickNoteInput');
            const text = input.value.trim();
            if (!text) return;

            const dueVal = document.getElementById('quickNoteDue').value;
            const calId = this.activeCalendarId !== 'all'
                ? this.activeCalendarId
                : Number(document.getElementById('quickNoteCalSelect').value || this.calendars[0].id);

            const dueIso = dueVal ? `${dueVal}:00` : null;
            if (dueIso) {
                const dueDt = parseLocalISO(dueIso);
                if (!dueDt || isNaN(dueDt.getTime()) || dueDt.getTime() < Date.now() - 5000) {
                    this.toast('Reminder alert time must be in the future', 'error');
                    return;
                }
            }
            const tzOffset = dueIso
                ? parseLocalISO(dueIso).getTimezoneOffset()
                : new Date().getTimezoneOffset();

            const calObj = this.calendars.find(c => c.id === calId);
            const submitBtn = document.getElementById('quickNoteSubmitBtn');
            const tempId = this._tempIdCounter--;
            const optimisticNote = {
                id: tempId,
                _optimistic: true,
                calendar_id: calId,
                created_by_id: this.user?.id || null,
                calendar_name: calObj?.name || '',
                calendar_color: calObj?.color || '#C86D51',
                calendar_emoji: calObj?.emoji || '💑',
                text,
                due_at: dueIso,
                tz_offset_minutes: tzOffset,
                completed: false,
                creator: this.user ? {
                    id: this.user.id,
                    username: this.user.username,
                    display_name: this.user.display_name,
                    avatar_color: this.user.avatar_color,
                } : null,
            };

            await this.runLocked('note_add', submitBtn, '', async () => {
                input.value = '';
                document.getElementById('quickNoteDue').value = '';
                document.getElementById('quickNoteOptions').hidden = true;
                this.upsertNoteLocal(optimisticNote);

                try {
                    const created = await this.api(`/api/calendars/${calId}/notes`, {
                        method: 'POST',
                        body: {
                            text,
                            due_at: dueIso,
                            tz_offset_minutes: tzOffset,
                        },
                    });
                    this.notes = this.notes.filter(n => n.id !== tempId);
                    this.upsertNoteLocal(created);

                    if (
                        dueVal &&
                        !this.pushSubscribedOnDevice &&
                        localStorage.getItem('calindar_notif_muted') !== '1' &&
                        ('Notification' in window) &&
                        Notification.permission === 'granted'
                    ) {
                        this.enablePushOnThisDevice({ silentIfUnsupported: true }).catch(() => {});
                    }
                } catch (err) {
                    this.notes = this.notes.filter(n => n.id !== tempId);
                    this.recomputeCalendarCounts();
                    this.renderEverything();
                    input.value = text;
                    if (dueVal) {
                        document.getElementById('quickNoteDue').value = dueVal;
                        document.getElementById('quickNoteOptions').hidden = false;
                    }
                    this.toast(err.message, 'error');
                }
            });
        }

        async toggleNote(noteId) {
            const lockKey = `note_toggle_${noteId}`;
            if (this.pendingLocks.has(lockKey)) return;
            const note = this.notes.find(n => n.id === noteId);
            if (!note || note._optimistic) return;

            const prevCompleted = note.completed;
            const prevCompletedBy = note.completed_by;
            const nextCompleted = !prevCompleted;

            await this.runLocked(lockKey, null, null, async () => {
                this.upsertNoteLocal({
                    ...note,
                    completed: nextCompleted,
                    completed_by: nextCompleted && this.user ? {
                        id: this.user.id,
                        display_name: this.user.display_name,
                    } : null,
                });

                try {
                    const updated = await this.api(`/api/notes/${noteId}`, {
                        method: 'PATCH',
                        body: { completed: nextCompleted },
                    });
                    this.upsertNoteLocal(updated);
                } catch (err) {
                    this.upsertNoteLocal({
                        ...note,
                        completed: prevCompleted,
                        completed_by: prevCompletedBy,
                    });
                    this.toast(err.message, 'error');
                }
            });
        }

        async deleteNote(noteId) {
            const lockKey = `note_del_${noteId}`;
            if (this.pendingLocks.has(lockKey)) return;
            const prevNote = this.notes.find(n => n.id === noteId);
            if (!prevNote || prevNote._optimistic) return;

            await this.runLocked(lockKey, null, null, async () => {
                this.optimisticDeletedNoteIds.add(noteId);
                this.notes = this.notes.filter(n => n.id !== noteId);
                this.recomputeCalendarCounts();
                this.saveOfflineSnapshot();
                this.renderEverything();

                try {
                    await this.api(`/api/notes/${noteId}`, { method: 'DELETE' });
                } catch (err) {
                    this.optimisticDeletedNoteIds.delete(noteId);
                    this.upsertNoteLocal(prevNote);
                    this.toast(err.message, 'error');
                } finally {
                    this.optimisticDeletedNoteIds.delete(noteId);
                }
            });
        }

        async clearCompletedNotes() {
            const targetCals = this.activeCalendarId !== 'all'
                ? [this.activeCalendarId]
                : [...new Set(this.notes.filter(n => n.completed).map(n => n.calendar_id))];
            if (targetCals.length === 0) return;

            const btn = document.getElementById('clearCompletedNotesBtn');
            const backupNotes = [...this.notes];
            await this.runLocked('notes_clear', btn, 'Clearing...', async () => {
                this.notes = this.notes.filter(n => !targetCals.includes(n.calendar_id) || !n.completed);
                this.recomputeCalendarCounts();
                this.saveOfflineSnapshot();
                this.renderEverything();

                try {
                    await Promise.all(
                        targetCals.map(cid => this.api(`/api/calendars/${cid}/notes/completed`, { method: 'DELETE' }))
                    );
                } catch (err) {
                    this.notes = backupNotes;
                    this.recomputeCalendarCounts();
                    this.saveOfflineSnapshot();
                    this.renderEverything();
                    this.toast(err.message, 'error');
                }
            });
        }

        // ---------------------------------------------------------------------
        // Profile Modal
        // ---------------------------------------------------------------------

        openProfileModal() {
            if (!this.user) return;
            document.getElementById('profDisplayName').value = this.user.display_name;
            document.getElementById('profCurrentPw').value = '';
            document.getElementById('profNewPw').value = '';
            document.querySelectorAll('#profColorSwatches .swatch').forEach(b => {
                b.classList.toggle('selected', b.dataset.color === this.user.avatar_color);
            });
            this.openModal('profileModal');
        }

        async handleProfileSubmit(e) {
            e.preventDefault();
            const display_name = document.getElementById('profDisplayName').value.trim();
            const avatar_color = document.querySelector('#profColorSwatches .swatch.selected')?.dataset.color || this.user.avatar_color;
            const current_password = document.getElementById('profCurrentPw').value;
            const new_password = document.getElementById('profNewPw').value;

            const body = { display_name, avatar_color };
            if (current_password && !new_password) {
                this.toast('Enter a new password (at least 4 characters) or clear Current Password', 'error');
                return;
            }
            if (new_password) {
                body.current_password = current_password;
                body.new_password = new_password;
            }

            const btn = document.getElementById('profileSubmitBtn');
            await this.runLocked('profile_save', btn, 'Saving...', async () => {
                try {
                    const res = await this.api('/api/auth/profile', { method: 'PATCH', body });
                    this.user = res.user;
                    this.renderUserFooter();
                    this.closeModal('profileModal');
                    this.toast('Profile saved', 'success');
                    this.refreshAllData().catch(() => {});
                } catch (err) {
                    this.toast(err.message, 'error');
                }
            });
        }

        // ---------------------------------------------------------------------
        // Smart Mobile & Desktop Reminder Engine (Service Worker Compatible)
        // ---------------------------------------------------------------------

        startReminderEngine() {
            this.stopReminderEngine();
            this.checkDueReminders();
            this.scheduleNextExactTimer();
            this.reminderTimer = setInterval(() => {
                this.checkScheduledClientAlarms();
                this.checkDueReminders();
                this.scheduleNextExactTimer();
                this.syncLockedScreenAudioStandby();
            }, 4000);
        }

        stopReminderEngine() {
            if (this.reminderTimer) {
                clearInterval(this.reminderTimer);
                this.reminderTimer = null;
            }
            if (this.exactReminderTimeout) {
                clearTimeout(this.exactReminderTimeout);
                this.exactReminderTimeout = null;
            }
        }

        getFiredMap() {
            try {
                return JSON.parse(localStorage.getItem('calindar_fired_v3') || '{}');
            } catch {
                return {};
            }
        }

        markReminderFired(key) {
            if (!key) return;
            const map = this.getFiredMap();
            map[key] = Date.now();
            const cutoff = Date.now() - 7 * 86400000;
            for (const [k, ts] of Object.entries(map)) {
                if (ts < cutoff) delete map[k];
            }
            localStorage.setItem('calindar_fired_v3', JSON.stringify(map));
        }

        scheduleNextExactTimer() {
            if (this.exactReminderTimeout) {
                clearTimeout(this.exactReminderTimeout);
                this.exactReminderTimeout = null;
            }
            if (!this.user) return;

            const nowMs = Date.now();
            const horizon = new Date(nowMs + 48 * 3600 * 1000);
            const fired = this.getFiredMap();
            let earliestFutureMs = Infinity;

            const occs = expandEventsForRange(this.events, new Date(nowMs - 5 * 60000), horizon);
            for (const occ of occs) {
                if (occ._optimistic || Number(occ.id) <= 0) continue;
                if (occ.reminder_minutes === null || occ.reminder_minutes === undefined) continue;
                const remMins = Number(occ.reminder_minutes);
                if (remMins < 0) continue;

                const dKey = makeEventDispatchKey(occ.id, occ.occurrenceStart, remMins);
                if (fired[dKey]) continue;

                const triggerMs = occ.occurrenceStart.getTime() - remMins * 60000;
                if (triggerMs > nowMs && triggerMs < earliestFutureMs) {
                    earliestFutureMs = triggerMs;
                }
            }

            for (const note of this.notes) {
                if (note.completed || !note.due_at) continue;
                const due = parseLocalISO(note.due_at);
                if (!due) continue;
                const dKey = makeNoteDispatchKey(note.id, due);
                if (fired[dKey]) continue;

                const dueMs = due.getTime();
                if (dueMs > nowMs && dueMs < earliestFutureMs) {
                    earliestFutureMs = dueMs;
                }
            }

            if (Number.isFinite(earliestFutureMs)) {
                const waitMs = Math.max(50, Math.min(2147483000, earliestFutureMs - nowMs + 80));
                this.exactReminderTimeout = setTimeout(() => {
                    this.checkDueReminders();
                    this.scheduleNextExactTimer();
                }, waitMs);
            }
        }

        checkDueReminders() {
            if (!this.user) return;
            const now = new Date();
            const nowMs = now.getTime();
            const horizon = new Date(nowMs + 26 * 3600 * 1000);
            const fired = this.getFiredMap();

            const occs = expandEventsForRange(this.events, new Date(nowMs - 10 * 60000), horizon);
            for (const occ of occs) {
                if (occ._optimistic || Number(occ.id) <= 0) continue;
                if (occ.reminder_minutes === null || occ.reminder_minutes === undefined) continue;
                const remMins = Number(occ.reminder_minutes);
                if (remMins < 0) continue;

                const triggerMs = occ.occurrenceStart.getTime() - remMins * 60000;
                const dispatchKey = makeEventDispatchKey(occ.id, occ.occurrenceStart, remMins);
                if (fired[dispatchKey]) continue;

                if (nowMs >= triggerMs && nowMs <= occ.occurrenceStart.getTime() + 5 * 60000) {
                    const minsLeft = Math.round((occ.occurrenceStart.getTime() - nowMs) / 60000);
                    let body;
                    if (minsLeft <= 0) {
                        body = `Starting now · ${occ.all_day ? 'All day' : formatReadableTime(occ.occurrenceStart)} (${occ.calendar_name || 'Calindar'})`;
                    } else if (minsLeft === 1) {
                        body = `Starts in 1 minute · ${formatReadableTime(occ.occurrenceStart)}`;
                    } else if (minsLeft < 60) {
                        body = `Starts in ${minsLeft} minutes · ${formatReadableTime(occ.occurrenceStart)}`;
                    } else if (minsLeft < 1440) {
                        const hrs = Math.round(minsLeft / 60);
                        body = `Starts in ${hrs} hour${hrs !== 1 ? 's' : ''} · ${formatReadableTime(occ.occurrenceStart)}`;
                    } else {
                        body = `Tomorrow · ${formatReadableTime(occ.occurrenceStart)}`;
                    }
                    this.markReminderFired(dispatchKey);
                    const isAlarm = occ.alarm_mode !== false;
                    if (isAlarm) {
                        this.triggerRingingAlarm({
                            alarm_mode: true,
                            alarm_key: dispatchKey,
                            dispatch_key: dispatchKey,
                            event_id: occ.id,
                            event_title: occ.title,
                            title: `⏰ ${occ.title}`,
                            body,
                            tag: `calindar-${dispatchKey}-b1`,
                            burst_index: 1,
                            total_bursts: 8,
                        });
                    } else {
                        this.fireAlert(`🔔 ${occ.title}`, body, `calindar-${dispatchKey}`);
                    }
                }
            }

            for (const note of this.notes) {
                if (note.completed || !note.due_at) continue;
                const due = parseLocalISO(note.due_at);
                if (!due) continue;
                const dispatchKey = makeNoteDispatchKey(note.id, due);
                if (fired[dispatchKey]) continue;
                if (nowMs >= due.getTime() && nowMs <= due.getTime() + 10 * 60000) {
                    this.markReminderFired(dispatchKey);
                    this.fireAlert('🔔 Shared Reminder', `${note.text} (${note.calendar_name || 'Calindar'})`, `calindar-${dispatchKey}`);
                }
            }
        }

        async fireAlert(title, message, tag = 'calindar-reminder') {
            this.toast(message, 'reminder', title, 9000);
            this.playSoftChime();

            if (
                'Notification' in window &&
                Notification.permission === 'granted' &&
                localStorage.getItem('calindar_notif_muted') !== '1'
            ) {
                try {
                    // Use ServiceWorker showNotification first (required on Android/iOS PWAs!)
                    if ('serviceWorker' in navigator) {
                        const reg = await navigator.serviceWorker.getRegistration('/');
                        if (reg && reg.showNotification) {
                            await reg.showNotification(title, {
                                body: message,
                                icon: '/static/icons/icon-192x192.png',
                                badge: '/static/icons/icon-192x192.png',
                                vibrate: [220, 100, 220],
                                renotify: true,
                                requireInteraction: true,
                                tag,
                            });
                            return;
                        }
                    }
                    new Notification(title, {
                        body: message,
                        icon: '/static/icons/icon-192x192.png',
                        tag,
                    });
                } catch {
                    // ignore
                }
            }
        }

        playSoftChime() {
            try {
                const Ctx = window.AudioContext || window.webkitAudioContext;
                if (!Ctx) return;
                if (!this.sharedAudioCtx || this.sharedAudioCtx.state === 'closed') {
                    this.sharedAudioCtx = new Ctx();
                }
                const ctx = this.sharedAudioCtx;
                if (ctx.state === 'suspended') {
                    ctx.resume().catch(() => {});
                }
                const notes = [587.33, 880];
                notes.forEach((freq, idx) => {
                    const osc = ctx.createOscillator();
                    const gain = ctx.createGain();
                    osc.type = 'sine';
                    osc.frequency.value = freq;
                    osc.connect(gain);
                    gain.connect(ctx.destination);
                    const start = ctx.currentTime + idx * 0.14;
                    gain.gain.setValueAtTime(0.08, start);
                    gain.gain.exponentialRampToValueAtTime(0.001, start + 0.35);
                    osc.start(start);
                    osc.stop(start + 0.36);
                });
            } catch {
                // ignore autoplay blocks
            }
        }

        // ---------------------------------------------------------------------
        // Full-Screen Ringing Phone Alarm Engine (Looping Audio + Vibrate + Snooze)
        // ---------------------------------------------------------------------

        async checkPendingSwAlarm() {
            if (!this.user) return;
            try {
                const res = await fetch('/calindar-active-alarm.json', { cache: 'no-store' });
                if (!res.ok) return;
                const data = await res.json();
                if (!data || !data.active) return;
                const aKey = data.alarm_key || data.dispatch_key || '';
                if (aKey && this.dismissedAlarmKeys.has(aKey)) {
                    this.clearSwAlarmState(aKey, data.tag);
                    return;
                }
                this.triggerRingingAlarm(data);
            } catch {
                // ignore when Service Worker is not yet controlling page
            }
        }

        clearSwAlarmState(alarmKey = '', tag = '') {
            try {
                if ('serviceWorker' in navigator && navigator.serviceWorker.controller) {
                    navigator.serviceWorker.controller.postMessage({
                        type: 'CLEAR_ALARM_STATE',
                        alarm_key: alarmKey,
                        tag,
                    });
                } else if ('serviceWorker' in navigator) {
                    navigator.serviceWorker.getRegistration('/').then((reg) => {
                        reg?.active?.postMessage({
                            type: 'CLEAR_ALARM_STATE',
                            alarm_key: alarmKey,
                            tag,
                        });
                    }).catch(() => {});
                }
            } catch {
                // ignore
            }
        }

        playAlarmBeepPattern() {
            let playedAny = false;

            // 1. Primary Loud HTML5 <audio> WAV Driver (plays at full volume & bypasses iPhone Silent Mode switch!)
            try {
                const audio = this.ensureMediaAlarmElement();
                if (this.mediaAudioMode !== 'ringing' || audio.src !== this.loudAlarmWavUrl) {
                    this.mediaAudioMode = 'ringing';
                    audio.src = this.loudAlarmWavUrl;
                    audio.loop = true;
                }
                audio.muted = false;
                audio.volume = 1.0;
                if (audio.paused) {
                    const p = audio.play();
                    if (p && typeof p.then === 'function') {
                        p.then(() => {
                            this.mediaUnlocked = true;
                            const h = document.getElementById('alarmTapAudioHint');
                            if (h) h.hidden = true;
                        }).catch(() => {
                            const h = document.getElementById('alarmTapAudioHint');
                            if (h) h.hidden = false;
                        });
                    }
                } else {
                    playedAny = true;
                }
            } catch {
                // ignore
            }

            // 2. Secondary High-Gain Web Audio Dual-Oscillator Driver (extra harmonic punch on Android & Desktop)
            try {
                const Ctx = window.AudioContext || window.webkitAudioContext;
                if (Ctx) {
                    if (!this.sharedAudioCtx || this.sharedAudioCtx.state === 'closed') {
                        this.sharedAudioCtx = new Ctx();
                    }
                    const ctx = this.sharedAudioCtx;
                    if (ctx.state === 'suspended') {
                        ctx.resume().catch(() => {});
                    }
                    if (ctx.state === 'running') {
                        playedAny = true;
                        const pulses = [
                            { offset: 0.00, freq: 880.0 },
                            { offset: 0.165, freq: 1174.66 },
                            { offset: 0.33, freq: 880.0 },
                            { offset: 0.495, freq: 1174.66 },
                        ];
                        for (const p of pulses) {
                            const osc = ctx.createOscillator();
                            const gain = ctx.createGain();
                            osc.type = 'sawtooth';
                            osc.frequency.value = p.freq;
                            osc.connect(gain);
                            gain.connect(ctx.destination);
                            const t0 = ctx.currentTime + p.offset;
                            gain.gain.setValueAtTime(0.001, t0);
                            gain.gain.linearRampToValueAtTime(0.45, t0 + 0.012);
                            gain.gain.setValueAtTime(0.42, t0 + 0.115);
                            gain.gain.exponentialRampToValueAtTime(0.001, t0 + 0.145);
                            osc.start(t0);
                            osc.stop(t0 + 0.15);
                        }
                    }
                }
            } catch {
                // ignore
            }

            const hintBtn = document.getElementById('alarmTapAudioHint');
            if (hintBtn && playedAny) {
                hintBtn.hidden = true;
            }
            return playedAny;
        }

        async acquireAlarmWakeLock() {
            try {
                if ('wakeLock' in navigator && document.visibilityState === 'visible') {
                    this.alarmWakeLock = await navigator.wakeLock.request('screen');
                }
            } catch {
                this.alarmWakeLock = null;
            }
        }

        releaseAlarmWakeLock() {
            if (this.alarmWakeLock) {
                this.alarmWakeLock.release().catch(() => {});
                this.alarmWakeLock = null;
            }
        }

        updateAlarmLiveClock() {
            const clockEl = document.getElementById('alarmClockNow');
            if (clockEl) {
                clockEl.textContent = formatReadableTime(new Date());
            }
        }

        triggerRingingAlarm(alarmPayload) {
            if (!alarmPayload) return;
            const alarmKey = String(alarmPayload.alarm_key || alarmPayload.dispatch_key || `local-${Date.now()}`);
            if (this.dismissedAlarmKeys.has(alarmKey)) return;

            const isAlreadyRingingSame = Boolean(
                this.activeRingingAlarm && this.activeRingingAlarm.alarm_key === alarmKey
            );

            const cleanTitle = (
                alarmPayload.event_title ||
                String(alarmPayload.title || 'Upcoming Alarm').replace(/^⏰\s*(RINGING\s*\(\d+\/\d+\)\s*·\s*)?/i, '')
            ).trim() || 'Upcoming Alarm';

            const prevAckToken = isAlreadyRingingSame ? (this.activeRingingAlarm?.ack_token || '') : '';
            this.activeRingingAlarm = {
                alarm_key: alarmKey,
                ack_token: alarmPayload.ack_token || prevAckToken || '',
                dispatch_key: alarmPayload.dispatch_key || alarmKey,
                tag: alarmPayload.tag || `calindar-${alarmKey}`,
                event_id: alarmPayload.event_id || null,
                title: cleanTitle,
                body: alarmPayload.body || 'Reminder time reached',
                burst_index: alarmPayload.burst_index || 1,
                total_bursts: alarmPayload.total_bursts || 8,
                is_preview: Boolean(alarmPayload.is_preview),
            };

            const titleEl = document.getElementById('alarmEventTitle');
            const metaEl = document.getElementById('alarmEventMeta');
            const badgeEl = document.getElementById('alarmBurstBadge');
            const modalEl = document.getElementById('ringingAlarmModal');
            if (!modalEl) return;

            if (titleEl) titleEl.textContent = cleanTitle;
            if (metaEl) metaEl.textContent = this.activeRingingAlarm.body;
            if (badgeEl) {
                const bIdx = this.activeRingingAlarm.burst_index;
                const bTot = this.activeRingingAlarm.total_bursts;
                badgeEl.innerHTML = bIdx > 1
                    ? `<i class="fa-solid fa-stopwatch"></i><span>RINGING · ALERT ${bIdx} OF ${bTot}</span>`
                    : `<i class="fa-solid fa-stopwatch"></i><span>CALINDAR PHONE ALARM</span>`;
            }

            this.updateAlarmLiveClock();
            modalEl.hidden = false;

            if (isAlreadyRingingSame && this.alarmBeepInterval) {
                return;
            }

            this.clearAlarmIntervalsOnly();
            this.acquireAlarmWakeLock();
            this.playAlarmBeepPattern();
            this.alarmBeepInterval = setInterval(() => this.playAlarmBeepPattern(), 1600);

            // Bind lock-screen OS MediaSession controls so user sees alarm title on lock screen & can tap Pause to stop!
            if ('mediaSession' in navigator) {
                try {
                    navigator.mediaSession.metadata = new MediaMetadata({
                        title: `⏰ ${cleanTitle}`,
                        artist: 'Calindar Alarm — Tap Pause or Open to Stop',
                        album: this.activeRingingAlarm.body,
                    });
                    navigator.mediaSession.playbackState = 'playing';
                    navigator.mediaSession.setActionHandler('pause', () => this.handleStopRingingAlarm());
                    navigator.mediaSession.setActionHandler('stop', () => this.handleStopRingingAlarm());
                } catch {
                    // ignore
                }
            }

            if ('vibrate' in navigator) {
                try {
                    navigator.vibrate([650, 180, 650, 180, 850]);
                } catch {
                    // ignore
                }
                this.alarmVibrateInterval = setInterval(() => {
                    try {
                        navigator.vibrate([650, 180, 650, 180, 850]);
                    } catch {
                        // ignore
                    }
                }, 1900);
            }

            this.alarmClockInterval = setInterval(() => this.updateAlarmLiveClock(), 1000);

            // Auto-silence continuous speaker ringing after 3 minutes if phone was left unattended
            this.alarmAutoStopTimeout = setTimeout(() => {
                this.clearAlarmIntervalsOnly();
            }, 180000);

            // Also surface OS banner if tab happens to be backgrounded when local timer hits
            if (
                document.visibilityState !== 'visible' &&
                'Notification' in window &&
                Notification.permission === 'granted' &&
                localStorage.getItem('calindar_notif_muted') !== '1'
            ) {
                navigator.serviceWorker?.getRegistration('/').then((reg) => {
                    reg?.active?.postMessage({
                        type: 'SHOW_NOTIFICATION',
                        title: `⏰ ${cleanTitle}`,
                        event_title: cleanTitle,
                        body: this.activeRingingAlarm?.body || '',
                        tag: this.activeRingingAlarm?.tag || 'calindar-alarm',
                        alarm_mode: true,
                        alarm_key: alarmKey,
                        dispatch_key: alarmKey,
                        event_id: this.activeRingingAlarm?.event_id || null,
                    });
                }).catch(() => {});
            }
        }

        clearAlarmIntervalsOnly() {
            if (this.alarmBeepInterval) {
                clearInterval(this.alarmBeepInterval);
                this.alarmBeepInterval = null;
            }
            if (this.alarmVibrateInterval) {
                clearInterval(this.alarmVibrateInterval);
                this.alarmVibrateInterval = null;
            }
            if (this.alarmClockInterval) {
                clearInterval(this.alarmClockInterval);
                this.alarmClockInterval = null;
            }
            if (this.alarmAutoStopTimeout) {
                clearTimeout(this.alarmAutoStopTimeout);
                this.alarmAutoStopTimeout = null;
            }
            if (this.mediaAlarmEl && this.mediaAudioMode === 'ringing') {
                this.mediaAlarmEl.pause();
                this.mediaAudioMode = 'idle';
            }
            if ('mediaSession' in navigator) {
                try {
                    navigator.mediaSession.playbackState = 'none';
                } catch {
                    // ignore
                }
            }
            if ('vibrate' in navigator) {
                try {
                    navigator.vibrate(0);
                } catch {
                    // ignore
                }
            }
            this.releaseAlarmWakeLock();
        }

        stopAlarmRingingLoop() {
            this.clearAlarmIntervalsOnly();
            this.activeRingingAlarm = null;
            const modalEl = document.getElementById('ringingAlarmModal');
            if (modalEl) modalEl.hidden = true;
            const hintBtn = document.getElementById('alarmTapAudioHint');
            if (hintBtn) hintBtn.hidden = true;
            if (this.user) {
                this.syncLockedScreenAudioStandby();
            }
        }

        async handleStopRingingAlarm() {
            const current = this.activeRingingAlarm;
            if (current && current.alarm_key) {
                this.dismissedAlarmKeys.add(current.alarm_key);
                this.markReminderFired(current.dispatch_key || current.alarm_key);
                this.scheduledClientAlarms = this.scheduledClientAlarms.filter(
                    x => x.payload.alarm_key !== current.alarm_key
                );
            }
            this.stopAlarmRingingLoop();
            if (!current) return;

            const aKey = current.alarm_key;
            this.clearSwAlarmState(aKey, current.tag);

            if (aKey && !current.is_preview && navigator.onLine) {
                this.api('/api/push/alarm-ack', {
                    method: 'POST',
                    body: {
                        alarm_key: aKey,
                        ack_token: current.ack_token || '',
                        endpoint: this.pushEndpoint || '',
                    },
                }).catch(() => {});
            }
            this.toast('Alarm stopped', 'info');
        }

        async handleSnoozeRingingAlarm(minutes = 10) {
            const current = this.activeRingingAlarm;
            if (current && current.alarm_key) {
                this.dismissedAlarmKeys.add(current.alarm_key);
                this.markReminderFired(current.dispatch_key || current.alarm_key);
                this.scheduledClientAlarms = this.scheduledClientAlarms.filter(
                    x => x.payload.alarm_key !== current.alarm_key
                );
            }
            this.stopAlarmRingingLoop();
            if (!current) return;

            const aKey = current.alarm_key;
            this.clearSwAlarmState(aKey, current.tag);

            let snoozeKey = `local-snooze-${Date.now()}`;
            let snoozeAckToken = '';
            if (!current.is_preview && navigator.onLine) {
                try {
                    const res = await this.api('/api/push/alarm-snooze', {
                        method: 'POST',
                        body: {
                            alarm_key: aKey,
                            ack_token: current.ack_token || '',
                            endpoint: this.pushEndpoint || '',
                            snooze_minutes: minutes,
                            title: current.title,
                            body: current.body,
                            event_id: current.event_id,
                        },
                    });
                    if (res && res.snooze_alarm_key) {
                        snoozeKey = res.snooze_alarm_key;
                        snoozeAckToken = res.ack_token || '';
                    }
                } catch {
                    // hardware-clocked <audio> standby + local fallback timer below guarantee snooze still rings!
                }
            }

            const snoozedPayload = {
                alarm_mode: true,
                alarm_key: snoozeKey,
                ack_token: snoozeAckToken,
                dispatch_key: snoozeKey,
                event_id: current.event_id,
                event_title: current.title,
                title: `⏰ ${current.title}`,
                body: `Snoozed ${minutes}m · ${current.body}`,
                tag: `calindar-${snoozeKey}-b1`,
                burst_index: 1,
                total_bursts: 5,
            };
            this.queueClientLockedScreenAlarm(Date.now() + minutes * 60000, snoozedPayload);

            const fallbackTimer = setTimeout(() => {
                this.localSnoozeTimeouts.delete(snoozeKey);
                this.checkScheduledClientAlarms();
            }, minutes * 60000 + 250);
            this.localSnoozeTimeouts.set(snoozeKey, fallbackTimer);

            this.toast(
                `Alarm snoozed for ${minutes} minutes — your phone will ring again even while locked.`,
                'info',
                `💤 Snoozed ${minutes}m`,
                5500
            );
        }

        // ---------------------------------------------------------------------
        // Modals, Mobile Drawers, Bottom Nav & Toasts
        // ---------------------------------------------------------------------

        openModal(id) {
            const el = document.getElementById(id);
            if (el) el.hidden = false;
        }

        closeModal(id) {
            const el = document.getElementById(id);
            if (el) el.hidden = true;
        }

        closeAllModals() {
            document.querySelectorAll('.modal-backdrop').forEach(el => {
                el.hidden = true;
            });
        }

        confirmDialog(title, message) {
            document.getElementById('confirmTitle').textContent = title;
            document.getElementById('confirmMessage').textContent = message;
            this.openModal('confirmModal');
            return new Promise((resolve) => {
                this.confirmResolver = resolve;
            });
        }

        resolveConfirm(result) {
            this.closeModal('confirmModal');
            if (this.confirmResolver) {
                const fn = this.confirmResolver;
                this.confirmResolver = null;
                fn(result);
            }
        }

        toast(message, type = 'info', heading = '', durationMs = 4200) {
            const container = document.getElementById('toastContainer');
            const el = document.createElement('div');
            el.className = `toast ${type}`;
            el.innerHTML = `
                <div class="toast-body">
                    ${heading ? `<strong>${escapeHtml(heading)}</strong>` : ''}
                    <span>${escapeHtml(message)}</span>
                </div>
                <button type="button" class="icon-btn-sm" aria-label="Dismiss">&times;</button>
            `;
            el.querySelector('button').addEventListener('click', () => el.remove());
            container.appendChild(el);
            setTimeout(() => {
                if (el.parentNode) el.remove();
            }, durationMs);
        }

        async copyText(text, label = 'Copied to clipboard') {
            try {
                await navigator.clipboard.writeText(text);
                this.toast(label, 'success');
            } catch {
                this.toast(`Code: ${text}`, 'info');
            }
        }

        setActiveMobileTab(tabName) {
            document.querySelectorAll('#mobileBottomNav .mob-nav-btn').forEach(b => {
                b.classList.toggle('active', b.dataset.mobNav === tabName);
            });
        }

        openLeftDrawer() {
            document.getElementById('rightPanel').classList.remove('open');
            document.getElementById('leftSidebar').classList.add('open');
            document.getElementById('sidebarBackdrop').hidden = false;
            this.setActiveMobileTab('spaces');
        }

        openRightDrawer() {
            document.getElementById('leftSidebar').classList.remove('open');
            document.getElementById('rightPanel').classList.add('open');
            document.getElementById('sidebarBackdrop').hidden = false;
            this.setActiveMobileTab('reminders');
        }

        closeMobileDrawers() {
            document.getElementById('leftSidebar').classList.remove('open');
            document.getElementById('rightPanel').classList.remove('open');
            document.getElementById('sidebarBackdrop').hidden = true;
            this.setActiveMobileTab('calendar');
        }

        // ---------------------------------------------------------------------
        // Event Listeners, Touch Swipe Gestures & Shortcuts
        // ---------------------------------------------------------------------

        bindSwatchGroup(containerId) {
            const wrap = document.getElementById(containerId);
            if (!wrap) return;
            wrap.querySelectorAll('.swatch').forEach(btn => {
                btn.addEventListener('click', () => {
                    wrap.querySelectorAll('.swatch').forEach(b => b.classList.remove('selected'));
                    btn.classList.add('selected');
                });
            });
        }

        stepPeriod(delta) {
            const d = new Date(this.viewDate);
            if (this.viewMode === 'month') {
                d.setDate(1);
                d.setMonth(d.getMonth() + delta);
            } else if (this.viewMode === 'week') {
                d.setDate(d.getDate() + delta * 7);
            } else {
                d.setDate(d.getDate() + delta * 14);
            }
            this.viewDate = d;
            this.renderToolbarHeading();
            this.renderCalendarCanvas();
        }

        jumpToToday() {
            const now = new Date();
            this.viewDate = new Date(now);
            this.selectedDate = new Date(now);
            this.closeMobileDrawers();
            this.setActiveMobileTab('today');
            this.renderEverything();
        }

        bindSwipeGestures() {
            const canvas = document.getElementById('calendarCanvas');
            if (!canvas) return;
            let startX = 0;
            let startY = 0;
            let ignoreSwipe = false;

            canvas.addEventListener('touchstart', (e) => {
                if (e.touches.length !== 1) return;
                // Don't hijack horizontal scrolling inside tablet week-grid
                const inScrollableWeek = e.target.closest('.week-grid') && window.innerWidth > 640;
                ignoreSwipe = Boolean(inScrollableWeek);
                startX = e.touches[0].clientX;
                startY = e.touches[0].clientY;
            }, { passive: true });

            canvas.addEventListener('touchend', (e) => {
                if (ignoreSwipe || e.changedTouches.length !== 1) return;
                const dx = e.changedTouches[0].clientX - startX;
                const dy = e.changedTouches[0].clientY - startY;
                if (Math.abs(dx) > 65 && Math.abs(dx) > Math.abs(dy) * 2.1) {
                    this.stepPeriod(dx < 0 ? 1 : -1);
                }
            }, { passive: true });
        }

        // ---------------------------------------------------------------------
        // AI Schedule Image & PDF Import Controller
        // ---------------------------------------------------------------------

        async openImportModal() {
            if (this.calendars.length === 0) {
                this.toast('Create or join a shared calendar first before importing a schedule', 'info');
                this.openCalendarModal();
                return;
            }

            this.closeMobileDrawers();
            this.populateImportTargetCalendars();
            this.setImportError('');
            this.openModal('importScheduleModal');

            try {
                const res = await this.api('/api/imports');
                this.storedImportDocs = res.documents || [];
                this.renderStoredImportsBar();

                if (this.activeImportDoc) {
                    const stillExists = this.storedImportDocs.some(d => d.id === this.activeImportDoc.id);
                    if (stillExists) {
                        this.renderActiveImportDocument(this.activeImportDoc);
                        return;
                    }
                }
                this.resetImportWorkspaceToUpload();
            } catch (err) {
                this.setImportError(err.message);
            }
        }

        populateImportTargetCalendars() {
            const sel = document.getElementById('importTargetCalSelect');
            if (!sel) return;
            sel.innerHTML = this.calendars.map(c =>
                `<option value="${c.id}">${escapeHtml(c.emoji)} ${escapeHtml(c.name)}</option>`
            ).join('');
            if (this.activeCalendarId !== 'all') {
                sel.value = String(this.activeCalendarId);
            } else if (this.calendars[0]) {
                sel.value = String(this.calendars[0].id);
            }
        }

        renderStoredImportsBar() {
            const bar = document.getElementById('storedImportsBar');
            const sel = document.getElementById('storedImportsSelect');
            if (!bar || !sel) return;

            if (!this.storedImportDocs || this.storedImportDocs.length === 0) {
                bar.hidden = true;
                return;
            }

            bar.hidden = false;
            const opts = ['<option value="">— Choose a stored schedule image / PDF —</option>'];
            for (const doc of this.storedImportDocs) {
                const kindIcon = doc.is_pdf ? '📄 PDF' : '🖼️ IMG';
                const period = doc.period_label ? ` (${doc.period_label})` : '';
                const namesInfo = doc.people_count > 0 ? ` · ${doc.people_count} names` : '';
                const selectedAttr = (this.activeImportDoc && this.activeImportDoc.id === doc.id) ? 'selected' : '';
                opts.push(
                    `<option value="${doc.id}" ${selectedAttr}>${kindIcon} · ${escapeHtml(doc.document_title || doc.original_filename)}${escapeHtml(period)}${escapeHtml(namesInfo)}</option>`
                );
            }
            sel.innerHTML = opts.join('');
            const delBtn = document.getElementById('deleteStoredDocBtn');
            if (delBtn) delBtn.hidden = !this.activeImportDoc;
        }

        resetImportWorkspaceToUpload() {
            this.activeImportDoc = null;
            this.activePersonExtraction = null;
            this.selectedImportEntryKeys.clear();
            this.importEntryTimeOverrides = {};
            this.legendEditsDirty = false;
            document.getElementById('importDropzoneWrap').hidden = false;
            document.getElementById('importDropzoneIdle').hidden = false;
            document.getElementById('importDropzoneBusy').hidden = true;
            document.getElementById('importAnalyzedWorkspace').hidden = true;
            const fileIn = document.getElementById('importFileInput');
            if (fileIn) fileIn.value = '';
            this.setImportError('');
            this.renderStoredImportsBar();
        }

        setImportError(msg) {
            const box = document.getElementById('importErrorBox');
            if (!box) return;
            if (!msg) {
                box.hidden = true;
                box.textContent = '';
            } else {
                box.textContent = msg;
                box.hidden = false;
            }
        }

        setImportDropzoneBusy(isBusy, title = '', sub = '') {
            const idle = document.getElementById('importDropzoneIdle');
            const busy = document.getElementById('importDropzoneBusy');
            if (idle) idle.hidden = isBusy;
            if (busy) busy.hidden = !isBusy;
            if (title) {
                const t = document.getElementById('importBusyTitle');
                if (t) t.textContent = title;
            }
            if (sub) {
                const s = document.getElementById('importBusySub');
                if (s) s.textContent = sub;
            }
        }

        async maybeOptimizeScheduleImageForUpload(file) {
            if (!file || !file.type || !file.type.startsWith('image/') || file.size <= 3_200_000) {
                return file;
            }
            return new Promise((resolve) => {
                const url = URL.createObjectURL(file);
                const img = new Image();
                img.onload = () => {
                    URL.revokeObjectURL(url);
                    try {
                        const maxDim = 3200;
                        let { naturalWidth: w, naturalHeight: h } = img;
                        if (!w || !h) {
                            resolve(file);
                            return;
                        }
                        if (Math.max(w, h) > maxDim) {
                            const scale = maxDim / Math.max(w, h);
                            w = Math.max(1, Math.round(w * scale));
                            h = Math.max(1, Math.round(h * scale));
                        }
                        const canvas = document.createElement('canvas');
                        canvas.width = w;
                        canvas.height = h;
                        const ctx = canvas.getContext('2d');
                        if (!ctx) {
                            resolve(file);
                            return;
                        }
                        ctx.fillStyle = '#FFFFFF';
                        ctx.fillRect(0, 0, w, h);
                        ctx.drawImage(img, 0, 0, w, h);
                        canvas.toBlob((blob) => {
                            if (blob && blob.size > 0 && blob.size < file.size) {
                                const stem = (file.name || 'schedule').replace(/\.[^.]+$/, '');
                                resolve(new File([blob], `${stem}.jpg`, { type: 'image/jpeg' }));
                            } else {
                                resolve(file);
                            }
                        }, 'image/jpeg', 0.92);
                    } catch {
                        resolve(file);
                    }
                };
                img.onerror = () => {
                    URL.revokeObjectURL(url);
                    resolve(file);
                };
                img.src = url;
            });
        }

        async handleScheduleFileSelected(file) {
            if (!file) return;
            this.setImportError('');
            document.getElementById('importDropzoneWrap').hidden = false;
            document.getElementById('importAnalyzedWorkspace').hidden = true;
            this.setImportDropzoneBusy(
                true,
                'Storing schedule & scanning names with AI...',
                `Uploading ${file.name}`
            );

            const uploadFile = await this.maybeOptimizeScheduleImageForUpload(file);
            const formData = new FormData();
            formData.append('file', uploadFile);
            formData.append('tz_offset_minutes', String(new Date().getTimezoneOffset()));
            const targetCal = document.getElementById('importTargetCalSelect')?.value;
            if (targetCal) {
                formData.append('calendar_id', targetCal);
            }

            try {
                const res = await this.api('/api/imports/upload', {
                    method: 'POST',
                    body: formData,
                });
                const doc = res.document;
                this.upsertStoredImportDoc(doc);
                this.renderActiveImportDocument(doc);
                this.toast(`Found ${doc.people?.length || 0} name(s) on schedule`, 'success');
            } catch (err) {
                this.setImportDropzoneBusy(false);
                if (err.payload?.document) {
                    this.upsertStoredImportDoc(err.payload.document);
                    this.renderActiveImportDocument(err.payload.document);
                }
                this.setImportError(err.message);
            }
        }

        upsertStoredImportDoc(doc) {
            if (!doc) return;
            const summary = {
                ...doc,
                people_count: doc.people ? doc.people.length : (doc.people_count || 0),
            };
            const idx = this.storedImportDocs.findIndex(d => d.id === doc.id);
            if (idx >= 0) {
                this.storedImportDocs[idx] = summary;
            } else {
                this.storedImportDocs.unshift(summary);
            }
            this.renderStoredImportsBar();
        }

        async loadStoredImportDocument(docId) {
            if (!docId) {
                this.resetImportWorkspaceToUpload();
                return;
            }
            this.setImportError('');
            try {
                const res = await this.api(`/api/imports/${docId}`);
                this.renderActiveImportDocument(res.document);
            } catch (err) {
                this.setImportError(err.message);
            }
        }

        async reanalyzeActiveImportDoc() {
            if (!this.activeImportDoc) return;
            this.setImportError('');
            const btn = document.getElementById('reanalyzeDocBtn');
            if (btn) btn.disabled = true;
            document.getElementById('importPersonLoading').hidden = false;
            document.getElementById('importPersonLoadingText').textContent = 'Scanning stored file for names, dates, and shift legend...';
            document.getElementById('importSelectNamePrompt').hidden = true;
            document.getElementById('importPersonResultBox').hidden = true;

            try {
                const res = await this.api(`/api/imports/${this.activeImportDoc.id}/analyze`, {
                    method: 'POST',
                    body: { tz_offset_minutes: new Date().getTimezoneOffset() },
                });
                this.upsertStoredImportDoc(res.document);
                this.renderActiveImportDocument(res.document);
                this.toast(`Detected ${res.document.people?.length || 0} name(s) on schedule`, 'success');
            } catch (err) {
                this.setImportError(err.message);
            } finally {
                document.getElementById('importPersonLoading').hidden = true;
                if (btn) btn.disabled = false;
            }
        }

        async deleteActiveStoredImportDoc() {
            const selId = Number(document.getElementById('storedImportsSelect')?.value || 0);
            const targetDoc = this.activeImportDoc || this.storedImportDocs.find(d => d.id === selId);
            if (!targetDoc) return;
            const ok = await this.confirmDialog(
                'Delete Stored Schedule?',
                `Remove "${targetDoc.original_filename}" from stored schedule files? Already-added calendar events will remain untouched.`
            );
            if (!ok) return;

            try {
                const delId = targetDoc.id;
                await this.api(`/api/imports/${delId}`, { method: 'DELETE' });
                this.storedImportDocs = this.storedImportDocs.filter(d => d.id !== delId);
                this.toast('Stored schedule file deleted', 'info');
                this.resetImportWorkspaceToUpload();
            } catch (err) {
                this.setImportError(err.message);
            }
        }

        renderActiveImportDocument(doc) {
            this.activeImportDoc = doc;
            this.activePersonExtraction = null;
            this.selectedImportEntryKeys.clear();
            this.importEntryTimeOverrides = {};
            this.legendEditsDirty = false;

            document.getElementById('importDropzoneWrap').hidden = true;
            this.setImportDropzoneBusy(false);
            document.getElementById('importAnalyzedWorkspace').hidden = false;
            this.renderStoredImportsBar();

            document.getElementById('importFileNameBadge').textContent = doc.original_filename;
            const rawLink = document.getElementById('importOpenRawLink');
            rawLink.href = doc.file_url;

            const imgEl = document.getElementById('importImagePreview');
            const pdfEl = document.getElementById('importPdfPreview');
            if (doc.is_pdf) {
                imgEl.hidden = true;
                imgEl.removeAttribute('src');
                pdfEl.src = doc.file_url;
                pdfEl.hidden = false;
            } else {
                pdfEl.hidden = true;
                pdfEl.removeAttribute('src');
                imgEl.src = doc.file_url;
                imgEl.hidden = false;
            }

            document.getElementById('importDocTitleText').textContent = doc.document_title || doc.original_filename;
            const periodEl = document.getElementById('importDocPeriodText');
            if (doc.period_label) {
                periodEl.textContent = doc.period_label;
                periodEl.hidden = false;
            } else {
                periodEl.hidden = true;
            }

            const unitEl = document.getElementById('importDocUnitText');
            if (doc.organization_unit) {
                unitEl.textContent = doc.organization_unit;
                unitEl.hidden = false;
            } else {
                unitEl.hidden = true;
            }

            const legend = Array.isArray(doc.legend) ? doc.legend : [];
            const metaCard = document.getElementById('importMetaCard');
            const hasRichMeta = Boolean(
                doc.analysis_status === 'analyzed' ||
                doc.period_label ||
                doc.organization_unit ||
                legend.length > 0 ||
                (doc.document_title && doc.document_title !== doc.original_filename)
            );
            if (metaCard) metaCard.hidden = !hasRichMeta;

            this.renderEditableImportLegend(doc);

            const people = Array.isArray(doc.people) ? doc.people : [];
            const countBadge = document.getElementById('importNamesCountBadge');
            countBadge.textContent = `${people.length} ${people.length === 1 ? 'name' : 'names'}`;

            const personSel = document.getElementById('importPersonSelect');
            if (people.length === 0) {
                personSel.innerHTML = '<option value="">— Click Re-scan on the left to detect names —</option>';
                personSel.disabled = true;
                document.getElementById('rescanPersonBtn').hidden = true;
                document.getElementById('importPersonLoading').hidden = true;
                document.getElementById('importSelectNamePrompt').hidden = false;
                document.getElementById('importPersonResultBox').hidden = true;
                return;
            }

            personSel.disabled = false;
            const hasGroups = people.some(p => Boolean(p.group));
            let html = `<option value="">— Select whose schedule to import (${people.length} found) —</option>`;

            if (hasGroups) {
                const groupsOrder = [];
                const byGroup = new Map();
                for (const p of people) {
                    const gName = p.group || 'Schedule Members';
                    if (!byGroup.has(gName)) {
                        byGroup.set(gName, []);
                        groupsOrder.push(gName);
                    }
                    byGroup.get(gName).push(p);
                }
                for (const gName of groupsOrder) {
                    html += `<optgroup label="${escapeHtml(gName)}">`;
                    for (const p of byGroup.get(gName)) {
                        html += `<option value="${escapeHtml(p.name)}">${escapeHtml(p.name)}</option>`;
                    }
                    html += '</optgroup>';
                }
            } else {
                for (const p of people) {
                    html += `<option value="${escapeHtml(p.name)}">${escapeHtml(p.name)}</option>`;
                }
            }
            personSel.innerHTML = html;

            document.getElementById('rescanPersonBtn').hidden = true;
            document.getElementById('importPersonLoading').hidden = true;
            document.getElementById('importPersonResultBox').hidden = true;
            document.getElementById('importSelectNamePrompt').hidden = false;

            if (people.length === 1) {
                personSel.value = people[0].name;
                this.handleImportPersonChanged(false);
            }
        }

        renderEditableImportLegend(doc) {
            const legendWrap = document.getElementById('importLegendWrap');
            const workList = document.getElementById('importLegendWorkList');
            const offList = document.getElementById('importLegendList');
            const noLegendBadge = document.getElementById('importNoLegendBadge');
            const hintEl = document.getElementById('importLegendHintText');
            const actionsWrap = document.getElementById('importLegendActions');
            if (!legendWrap || !workList || !offList) return;

            const legend = Array.isArray(doc?.legend) ? doc.legend : [];
            if (legend.length === 0) {
                legendWrap.hidden = true;
                workList.innerHTML = '';
                offList.innerHTML = '';
                if (actionsWrap) actionsWrap.hidden = true;
                return;
            }

            legendWrap.hidden = false;
            const noExplicitLegend = doc.has_explicit_legend === false;
            if (noLegendBadge) noLegendBadge.hidden = !noExplicitLegend;
            if (hintEl) {
                hintEl.classList.toggle('highlight', noExplicitLegend);
                hintEl.textContent = noExplicitLegend
                    ? 'No legend was printed on this schedule — AI estimated these shift hours. Edit any start/end times below!'
                    : 'Adjust any shift start/end times below to update all matching days automatically.';
            }

            const workItems = legend.filter(item => Boolean(item.is_work_shift) && !item.all_day);
            const otherItems = legend.filter(item => !item.is_work_shift || item.all_day);

            workList.innerHTML = workItems.map(item => {
                const sVal = item.start_time_24h || '09:00';
                const eVal = item.end_time_24h || '17:00';
                const isOvernight = Boolean(item.ends_next_day || (eVal && sVal && eVal < sVal));
                return `
                    <div class="legend-edit-row" data-legend-row="${escapeHtml(item.code)}">
                        <div class="legend-edit-top">
                            <span class="legend-edit-name">
                                <code>${escapeHtml(item.code)}</code>
                                <span>${escapeHtml(item.label)}</span>
                            </span>
                            <span class="overnight-mini-tag" data-overnight-tag="${escapeHtml(item.code)}" ${isOvernight ? '' : 'hidden'}>+1d Overnight</span>
                        </div>
                        <div class="legend-edit-times">
                            <input
                                type="time"
                                class="legend-time-input"
                                data-legend-code="${escapeHtml(item.code)}"
                                data-role="start"
                                value="${escapeHtml(sVal)}"
                                aria-label="${escapeHtml(item.code)} shift start time"
                            >
                            <span class="legend-time-arrow">to</span>
                            <input
                                type="time"
                                class="legend-time-input"
                                data-legend-code="${escapeHtml(item.code)}"
                                data-role="end"
                                value="${escapeHtml(eVal)}"
                                aria-label="${escapeHtml(item.code)} shift end time"
                            >
                        </div>
                    </div>
                `;
            }).join('');

            offList.innerHTML = otherItems.map(item => {
                const suffix = item.is_work_shift ? ' · All day' : ' · Skipped';
                return `
                    <span class="legend-chip ${item.is_work_shift ? '' : 'off'}">
                        <code>${escapeHtml(item.code)}</code>
                        <span>${escapeHtml(item.label)}${escapeHtml(suffix)}</span>
                    </span>
                `;
            }).join('');

            this.legendEditsDirty = false;
            if (actionsWrap) actionsWrap.hidden = true;

            workList.querySelectorAll('.legend-time-input').forEach(inp => {
                inp.addEventListener('input', () => {
                    const code = inp.dataset.legendCode;
                    const row = workList.querySelector(`[data-legend-row="${CSS.escape(code)}"]`);
                    if (row) {
                        const s = row.querySelector('[data-role="start"]')?.value || '';
                        const e = row.querySelector('[data-role="end"]')?.value || '';
                        const tag = row.querySelector('[data-overnight-tag]');
                        if (tag) tag.hidden = !(s && e && e < s);
                    }
                    this.legendEditsDirty = true;
                    if (actionsWrap) actionsWrap.hidden = false;
                });
            });
        }

        collectLegendFormUpdates() {
            const workList = document.getElementById('importLegendWorkList');
            if (!workList) return [];
            const updates = [];
            workList.querySelectorAll('[data-legend-row]').forEach(row => {
                const code = row.dataset.legendRow;
                const start_time_24h = row.querySelector('[data-role="start"]')?.value || '';
                const end_time_24h = row.querySelector('[data-role="end"]')?.value || '';
                if (code && start_time_24h && end_time_24h) {
                    updates.push({ code, start_time_24h, end_time_24h });
                }
            });
            return updates;
        }

        async handleSaveLegendTimes(silent = false) {
            if (!this.activeImportDoc) return true;
            const updates = this.collectLegendFormUpdates();
            if (updates.length === 0) return true;

            for (const u of updates) {
                if (u.start_time_24h === u.end_time_24h) {
                    this.setImportError(`Shift "${u.code}" start and end time cannot be identical`);
                    return false;
                }
            }

            const btn = document.getElementById('saveLegendTimesBtn');
            const selectedPerson = document.getElementById('importPersonSelect')?.value || '';
            this.setImportError('');

            let ok = false;
            await this.runLocked('save_legend_times', silent ? null : btn, 'Applying...', async () => {
                try {
                    const res = await this.api(`/api/imports/${this.activeImportDoc.id}/legend`, {
                        method: 'PATCH',
                        body: {
                            legend: updates,
                            person_name: selectedPerson,
                            tz_offset_minutes: new Date().getTimezoneOffset(),
                        },
                    });
                    this.activeImportDoc = res.document;
                    this.upsertStoredImportDoc(res.document);
                    this.renderEditableImportLegend(res.document);

                    if (res.person_schedule) {
                        this.activePersonExtraction = res.person_schedule;
                        this.importEntryTimeOverrides = {};
                        this.selectedImportEntryKeys = new Set(
                            (res.person_schedule.entries || [])
                                .filter(e => e.importable && e.status === 'upcoming')
                                .map(e => e.entry_key)
                        );
                        this.renderImportedPersonSchedule();
                    }
                    if (!silent) {
                        this.toast('Shift hours updated!', 'success');
                    }
                    ok = true;
                } catch (err) {
                    this.setImportError(err.message);
                    ok = false;
                }
            });
            return ok;
        }

        async handleImportPersonChanged(forceRefresh = false) {
            const personName = document.getElementById('importPersonSelect')?.value || '';
            const rescanBtn = document.getElementById('rescanPersonBtn');
            this.setImportError('');

            if (!personName || !this.activeImportDoc) {
                if (rescanBtn) rescanBtn.hidden = true;
                document.getElementById('importPersonLoading').hidden = true;
                document.getElementById('importPersonResultBox').hidden = true;
                document.getElementById('importSelectNamePrompt').hidden = false;
                return;
            }

            if (rescanBtn) rescanBtn.hidden = false;
            document.getElementById('importSelectNamePrompt').hidden = true;
            document.getElementById('importPersonResultBox').hidden = true;
            document.getElementById('importPersonLoading').hidden = false;
            document.getElementById('importPersonLoadingText').textContent =
                `Analyzing ${personName}'s active work shifts...`;

            try {
                const res = await this.api(`/api/imports/${this.activeImportDoc.id}/extract-schedule`, {
                    method: 'POST',
                    body: {
                        person_name: personName,
                        tz_offset_minutes: new Date().getTimezoneOffset(),
                        force_refresh: Boolean(forceRefresh),
                    },
                });
                this.activePersonExtraction = res;
                this.importEntryTimeOverrides = {};
                this.selectedImportEntryKeys = new Set(
                    (res.entries || [])
                        .filter(e => e.importable && e.status === 'upcoming')
                        .map(e => e.entry_key)
                );
                this.renderImportedPersonSchedule();
            } catch (err) {
                document.getElementById('importSelectNamePrompt').hidden = false;
                this.setImportError(err.message);
            } finally {
                document.getElementById('importPersonLoading').hidden = true;
            }
        }

        getEffectiveEntryTiming(entry) {
            const ov = this.importEntryTimeOverrides[entry.entry_key];
            const isWork = (ov && typeof ov.is_work_shift === 'boolean')
                ? ov.is_work_shift
                : Boolean(entry.is_work_shift);
            const code = (ov && ov.code) ? ov.code : (entry.code || 'OFF');
            const label = (ov && ov.label) ? ov.label : (entry.label || code);

            if (!isWork) {
                const startDt = parseLocalISO(`${entry.iso_date}T00:00:00`);
                const endDt = parseLocalISO(`${entry.iso_date}T23:59:59`);
                return {
                    isWork: false,
                    allDay: true,
                    code,
                    label,
                    start24: '',
                    end24: '',
                    startDt,
                    endDt,
                    endsNextDay: false,
                    status: 'off_duty',
                    importable: false,
                };
            }

            const hasTimedOverride = Boolean(ov && ov.start_time_24h && ov.end_time_24h);
            const allDay = hasTimedOverride ? false : Boolean(entry.all_day);

            if (allDay || !hasTimedOverride) {
                const startDt = parseLocalISO(entry.start_time);
                const endDt = parseLocalISO(entry.end_time);
                return {
                    isWork: true,
                    allDay,
                    code,
                    label,
                    start24: entry.start_time_24h || (startDt ? toTimeInputValue(startDt) : '09:00'),
                    end24: entry.end_time_24h || (endDt ? toTimeInputValue(endDt) : '17:00'),
                    startDt,
                    endDt,
                    endsNextDay: Boolean(entry.ends_next_day),
                    status: entry.status,
                    importable: Boolean(entry.importable),
                };
            }

            const start24 = ov.start_time_24h;
            const end24 = ov.end_time_24h;
            const startDt = parseLocalISO(`${entry.iso_date}T${start24}:00`);
            const endsNextDay = end24 < start24;
            const endBase = parseLocalISO(`${entry.iso_date}T${end24}:00`);
            if (endsNextDay && endBase) {
                endBase.setDate(endBase.getDate() + 1);
            }
            const isPast = startDt ? (startDt.getTime() < Date.now() - 5000) : true;
            return {
                isWork: true,
                allDay: false,
                code,
                label,
                start24,
                end24,
                startDt,
                endDt: endBase,
                endsNextDay,
                status: isPast ? 'past' : 'upcoming',
                importable: !isPast,
            };
        }

        renderImportedPersonSchedule() {
            const data = this.activePersonExtraction;
            const resultBox = document.getElementById('importPersonResultBox');
            if (!data || !resultBox) return;

            resultBox.hidden = false;
            const todayIso = toDateInputValue(new Date());
            const rawEntries = data.entries || [];
            const docLegend = Array.isArray(this.activeImportDoc?.legend) ? this.activeImportDoc.legend : [];

            let upcomingCount = 0;
            let pastCount = 0;
            let offCount = 0;
            let workTotal = 0;
            for (const e of rawEntries) {
                const eff = this.getEffectiveEntryTiming(e);
                if (!eff.isWork) {
                    offCount += 1;
                } else {
                    workTotal += 1;
                    if (eff.status === 'upcoming') upcomingCount += 1;
                    else pastCount += 1;
                }
            }

            const pills = [];
            pills.push(
                `<span class="import-stat-pill upcoming"><i class="fa-solid fa-circle-check"></i> ${upcomingCount} Upcoming Work Shifts</span>`
            );
            if (pastCount > 0) {
                pills.push(`<span class="import-stat-pill">${pastCount} Past Skipped</span>`);
            }
            if (offCount > 0) {
                pills.push(`<span class="import-stat-pill">${offCount} Off-Duty Skipped</span>`);
            }
            if (data.row_total_printed) {
                pills.push(
                    `<span class="import-stat-pill verified">Sheet Total: ${escapeHtml(data.row_total_printed)} (${workTotal} shifts)</span>`
                );
            }
            document.getElementById('importSummaryPills').innerHTML = pills.join('');

            const hideSkipped = Boolean(document.getElementById('importHideSkippedCheck')?.checked);
            const entries = rawEntries.filter(e => {
                if (!hideSkipped) return true;
                return this.getEffectiveEntryTiming(e).status === 'upcoming';
            });
            const listEl = document.getElementById('importEntriesList');

            if (entries.length === 0) {
                listEl.innerHTML = `<div class="import-empty-step" style="border:none;">No upcoming active work shifts to show.</div>`;
            } else {
                listEl.innerHTML = entries.map(entry => {
                    const eff = this.getEffectiveEntryTiming(entry);
                    const startDt = eff.startDt;
                    const endDt = eff.endDt;
                    const dateLabel = startDt
                        ? `${SHORT_DAYS[startDt.getDay()]}, ${SHORT_MONTHS[startDt.getMonth()]} ${startDt.getDate()}`
                        : entry.iso_date;

                    const isUpcoming = eff.importable && eff.status === 'upcoming';
                    const isFutureOrToday = entry.iso_date >= todayIso;
                    const canEditRowTime = Boolean(eff.isWork && !eff.allDay && isFutureOrToday);
                    const canSwitchCode = Boolean(isFutureOrToday && docLegend.length > 0);
                    const isChecked = isUpcoming && this.selectedImportEntryKeys.has(entry.entry_key);

                    let badgeHtml = '<span class="import-entry-badge" data-row-badge>Upcoming</span>';
                    if (eff.status === 'past') {
                        badgeHtml = '<span class="import-entry-badge past" data-row-badge>Past · Skipped</span>';
                    } else if (eff.status === 'off_duty') {
                        badgeHtml = '<span class="import-entry-badge off" data-row-badge>Off · Skipped</span>';
                    }

                    let codeHtml = `<span class="import-entry-code">${escapeHtml(eff.code || '•')}</span>`;
                    if (canSwitchCode) {
                        const currNorm = (eff.code || '').trim().toUpperCase();
                        const hasCurrInLegend = docLegend.some(l => (l.code || '').trim().toUpperCase() === currNorm);
                        const opts = [];
                        if (!hasCurrInLegend && eff.code) {
                            opts.push(`<option value="${escapeHtml(eff.code)}" selected>${escapeHtml(eff.code)}</option>`);
                        }
                        for (const leg of docLegend) {
                            const lCode = (leg.code || '').trim();
                            if (!lCode) continue;
                            const sel = lCode.toUpperCase() === currNorm ? 'selected' : '';
                            opts.push(`<option value="${escapeHtml(lCode)}" ${sel}>${escapeHtml(lCode)}</option>`);
                        }
                        if (!docLegend.some(l => !l.is_work_shift)) {
                            const offSel = (!eff.isWork && !hasCurrInLegend) ? 'selected' : '';
                            opts.push(`<option value="OFF" ${offSel}>OFF</option>`);
                        }
                        codeHtml = `
                            <select
                                class="import-entry-code-select"
                                data-entry-code-key="${escapeHtml(entry.entry_key)}"
                                aria-label="Shift code on ${escapeHtml(dateLabel)}"
                                title="Click to change shift code on ${escapeHtml(dateLabel)}"
                            >${opts.join('')}</select>
                        `;
                    }

                    let timeHtml = '';
                    if (canEditRowTime) {
                        timeHtml = `
                            <div class="import-entry-time-editor">
                                <input
                                    type="time"
                                    class="entry-time-input"
                                    data-entry-key="${escapeHtml(entry.entry_key)}"
                                    data-role="start"
                                    value="${escapeHtml(eff.start24)}"
                                    aria-label="Shift start time on ${escapeHtml(dateLabel)}"
                                >
                                <span class="legend-time-arrow">–</span>
                                <input
                                    type="time"
                                    class="entry-time-input"
                                    data-entry-key="${escapeHtml(entry.entry_key)}"
                                    data-role="end"
                                    value="${escapeHtml(eff.end24)}"
                                    aria-label="Shift end time on ${escapeHtml(dateLabel)}"
                                >
                                <span class="overnight-mini-tag" data-entry-overnight ${eff.endsNextDay ? '' : 'hidden'}>+1d</span>
                            </div>
                        `;
                    } else {
                        let timeSpan = 'Off Duty / Leave';
                        if (eff.isWork) {
                            if (eff.allDay) {
                                timeSpan = 'All day work shift';
                            } else if (startDt && endDt) {
                                timeSpan = eff.endsNextDay
                                    ? `${formatReadableTime(startDt)} – ${SHORT_MONTHS[endDt.getMonth()]} ${endDt.getDate()}, ${formatReadableTime(endDt)} (Overnight)`
                                    : `${formatReadableTime(startDt)} – ${formatReadableTime(endDt)}`;
                            }
                        }
                        if (entry.notes) {
                            timeSpan += ` · ${entry.notes}`;
                        }
                        timeHtml = `<span class="import-entry-time">${escapeHtml(timeSpan)}</span>`;
                    }

                    return `
                        <div class="import-entry-row ${isUpcoming ? '' : 'skipped'}" data-entry-row="${escapeHtml(entry.entry_key)}">
                            <input
                                type="checkbox"
                                class="import-entry-check"
                                data-entry-key="${escapeHtml(entry.entry_key)}"
                                aria-label="Include shift on ${escapeHtml(dateLabel)}"
                                ${isChecked ? 'checked' : ''}
                                ${isUpcoming ? '' : 'disabled'}
                            >
                            <span class="import-entry-date">${escapeHtml(dateLabel)}</span>
                            ${codeHtml}
                            <span class="import-entry-main">
                                <span class="import-entry-title">${escapeHtml(eff.label)}</span>
                                ${timeHtml}
                            </span>
                            ${badgeHtml}
                        </div>
                    `;
                }).join('');

                listEl.querySelectorAll('.import-entry-check').forEach(chk => {
                    chk.addEventListener('change', () => {
                        if (chk.disabled) return;
                        const key = chk.dataset.entryKey;
                        if (chk.checked) this.selectedImportEntryKeys.add(key);
                        else this.selectedImportEntryKeys.delete(key);
                        this.updateCommitImportButtonState();
                    });
                });

                listEl.querySelectorAll('.import-entry-code-select').forEach(sel => {
                    sel.addEventListener('change', () => {
                        const key = sel.dataset.entryCodeKey;
                        const newCode = sel.value;
                        const leg = docLegend.find(l => (l.code || '').trim().toUpperCase() === newCode.trim().toUpperCase());
                        if (!leg || !leg.is_work_shift) {
                            this.importEntryTimeOverrides[key] = {
                                code: leg ? leg.code : 'OFF',
                                label: leg ? leg.label : 'OFF DUTY',
                                is_work_shift: false,
                            };
                            this.selectedImportEntryKeys.delete(key);
                        } else {
                            let cleanTitle = leg.label || leg.code;
                            if (leg.code && leg.code.length <= 6 && !cleanTitle.toUpperCase().includes(`(${leg.code.toUpperCase()})`)) {
                                cleanTitle = cleanTitle.toUpperCase() === leg.code.toUpperCase()
                                    ? `Shift ${leg.code}`
                                    : `${cleanTitle} (${leg.code})`;
                            }
                            this.importEntryTimeOverrides[key] = {
                                code: leg.code,
                                label: cleanTitle,
                                is_work_shift: true,
                                start_time_24h: leg.start_time_24h || '07:00',
                                end_time_24h: leg.end_time_24h || '15:00',
                            };
                            const targetEntry = (this.activePersonExtraction?.entries || []).find(e => e.entry_key === key);
                            if (targetEntry && this.getEffectiveEntryTiming(targetEntry).status === 'upcoming') {
                                this.selectedImportEntryKeys.add(key);
                            }
                        }
                        this.setImportError('');
                        this.renderImportedPersonSchedule();
                    });
                });

                listEl.querySelectorAll('.entry-time-input').forEach(inp => {
                    inp.addEventListener('change', () => {
                        const key = inp.dataset.entryKey;
                        const row = listEl.querySelector(`[data-entry-row="${CSS.escape(key)}"]`);
                        if (!row) return;
                        const sVal = row.querySelector('[data-role="start"]')?.value || '';
                        const eVal = row.querySelector('[data-role="end"]')?.value || '';
                        if (!sVal || !eVal) return;
                        if (sVal === eVal) {
                            this.setImportError('Shift start and end time cannot be identical');
                            return;
                        }
                        this.setImportError('');
                        const prev = this.importEntryTimeOverrides[key] || {};
                        this.importEntryTimeOverrides[key] = {
                            ...prev,
                            is_work_shift: true,
                            start_time_24h: sVal,
                            end_time_24h: eVal,
                        };
                        const targetEntry = (this.activePersonExtraction?.entries || []).find(e => e.entry_key === key);
                        if (targetEntry) {
                            const eff = this.getEffectiveEntryTiming(targetEntry);
                            if (eff.status === 'upcoming') {
                                this.selectedImportEntryKeys.add(key);
                            } else {
                                this.selectedImportEntryKeys.delete(key);
                            }
                        }
                        this.renderImportedPersonSchedule();
                    });
                });
            }

            this.updateCommitImportButtonState();
        }

        updateCommitImportButtonState() {
            const btn = document.getElementById('commitImportBtn');
            const txt = document.getElementById('commitImportBtnText');
            if (!btn || !txt) return;

            const count = this.selectedImportEntryKeys.size;
            btn.disabled = count === 0;
            if (count === 0) {
                txt.textContent = 'No Upcoming Shifts to Add';
            } else {
                txt.textContent = `Add ${count} Upcoming Shift${count === 1 ? '' : 's'} to Calendar`;
            }
        }

        async handleCommitImportedSchedule() {
            if (!this.activeImportDoc || !this.activePersonExtraction) return;
            if (this.pendingLocks.has('import_commit')) return;

            // Auto-apply any unapplied legend shift time edits before committing!
            if (this.legendEditsDirty) {
                const savedOk = await this.handleSaveLegendTimes(true);
                if (!savedOk) return;
            }

            const count = this.selectedImportEntryKeys.size;
            if (count === 0) return;

            const calendarId = Number(document.getElementById('importTargetCalSelect')?.value);
            const reminderMinutes = Number(document.getElementById('importReminderSelect')?.value ?? 30);
            const includeName = Boolean(document.getElementById('importIncludeNameCheck')?.checked);
            const alarmMode = reminderMinutes >= 0 && Boolean(document.getElementById('importAlarmModeCheck')?.checked);
            const btn = document.getElementById('commitImportBtn');

            this.unlockAudioOnUserGesture();
            if (
                reminderMinutes >= 0 &&
                !this.pushSubscribedOnDevice &&
                localStorage.getItem('calindar_notif_muted') !== '1' &&
                !(this.isIosDevice() && !this.isStandaloneMode()) &&
                ('Notification' in window) &&
                Notification.permission !== 'denied'
            ) {
                if (Notification.permission === 'default') {
                    try {
                        await Notification.requestPermission();
                    } catch {
                        // ignore
                    }
                }
                if (Notification.permission === 'granted') {
                    this.enablePushOnThisDevice({ silentIfUnsupported: true }).catch(() => {});
                }
            }

            this.setImportError('');
            await this.runLocked('import_commit', btn, `Importing ${count} Shift${count === 1 ? '' : 's'}...`, async () => {
                try {
                    const res = await this.api(`/api/imports/${this.activeImportDoc.id}/commit`, {
                        method: 'POST',
                        body: {
                            calendar_id: calendarId,
                            person_name: this.activePersonExtraction.person_name,
                            include_name_in_title: includeName,
                            reminder_minutes: reminderMinutes,
                            alarm_mode: alarmMode,
                            category: 'schedule',
                            tz_offset_minutes: new Date().getTimezoneOffset(),
                            selected_entry_keys: [...this.selectedImportEntryKeys],
                            entry_time_overrides: this.importEntryTimeOverrides,
                        },
                    });

                    await this.refreshAllData();
                    if (res.first_event_date) {
                        const jumpDt = parseLocalISO(`${res.first_event_date}T09:00:00`);
                        if (jumpDt && !isNaN(jumpDt.getTime())) {
                            this.selectedDate = jumpDt;
                            this.viewDate = new Date(jumpDt.getFullYear(), jumpDt.getMonth(), 1);
                            this.renderEverything();
                        }
                    }
                    this.closeModal('importScheduleModal');
                    this.toast(res.message || `Imported ${res.created_count} upcoming shift(s)!`, 'success');
                } catch (err) {
                    this.setImportError(err.message);
                }
            });
            this.updateCommitImportButtonState();
        }

        bindUI() {
            this.bindSwipeGestures();

            // Theme, Notifications & PWA Install
            document.getElementById('themeToggleBtn')?.addEventListener('click', () => this.toggleTheme());
            document.getElementById('authThemeToggle')?.addEventListener('click', () => this.toggleTheme());
            document.getElementById('notifToggleBtn')?.addEventListener('click', () => this.openNotifModal());
            document.getElementById('mobileBellBtn')?.addEventListener('click', () => this.openNotifModal());
            document.getElementById('notifModalToggleBtn')?.addEventListener('click', () => this.handleNotifModalToggle());
            document.getElementById('sendTestPushBtn')?.addEventListener('click', () => this.sendTestPush());
            document.getElementById('sendTestAlarmBtn')?.addEventListener('click', () => this.sendTestRingingAlarm());
            document.getElementById('previewAlarmNowBtn')?.addEventListener('click', () => this.previewLoudAlarmNow());
            document.getElementById('eventPreviewAlarmSoundBtn')?.addEventListener('click', () => this.previewLoudAlarmNow());
            document.getElementById('stopRingingAlarmBtn')?.addEventListener('click', (e) => {
                e.stopPropagation();
                this.handleStopRingingAlarm();
            });
            document.getElementById('snoozeAlarm5Btn')?.addEventListener('click', (e) => {
                e.stopPropagation();
                this.handleSnoozeRingingAlarm(5);
            });
            document.getElementById('snoozeAlarm10Btn')?.addEventListener('click', (e) => {
                e.stopPropagation();
                this.handleSnoozeRingingAlarm(10);
            });
            document.getElementById('alarmTapAudioHint')?.addEventListener('click', () => {
                this.playAlarmBeepPattern();
            });
            document.getElementById('pushPromptActionBtn')?.addEventListener('click', () => this.handlePushPromptAction());
            document.getElementById('pushPromptDismissBtn')?.addEventListener('click', () => {
                sessionStorage.setItem('calindar_push_banner_dismissed', '1');
                const banner = document.getElementById('pushPromptBanner');
                if (banner) banner.hidden = true;
            });
            document.getElementById('installPwaBtn')?.addEventListener('click', () => this.triggerInstallFlow());
            document.getElementById('authInstallBtn')?.addEventListener('click', () => this.triggerInstallFlow());

            // Auth tabs & forms
            document.getElementById('tabLogin')?.addEventListener('click', () => this.switchAuthTab('login'));
            document.getElementById('tabRegister')?.addEventListener('click', () => this.switchAuthTab('register'));
            document.getElementById('loginForm')?.addEventListener('submit', (e) => this.handleLogin(e));
            document.getElementById('registerForm')?.addEventListener('submit', (e) => this.handleRegister(e));

            document.getElementById('regUsername')?.addEventListener('input', () => {
                clearTimeout(this.usernameCheckTimer);
                this.usernameCheckTimer = setTimeout(() => this.checkRegUsername(), 300);
            });

            this.bindSwatchGroup('regColorSwatches');
            this.bindSwatchGroup('calColorSwatches');
            this.bindSwatchGroup('profColorSwatches');

            document.querySelectorAll('#calEmojiPicker .emoji-opt').forEach(btn => {
                btn.addEventListener('click', () => {
                    document.querySelectorAll('#calEmojiPicker .emoji-opt').forEach(b => b.classList.remove('selected'));
                    btn.classList.add('selected');
                });
            });

            // Sidebar & navigation
            document.getElementById('logoutBtn')?.addEventListener('click', () => this.handleLogout());
            document.getElementById('openProfileBtn')?.addEventListener('click', () => this.openProfileModal());
            document.getElementById('profileForm')?.addEventListener('submit', (e) => this.handleProfileSubmit(e));

            document.getElementById('allCalendarsBtn')?.addEventListener('click', () => {
                this.activeCalendarId = 'all';
                this.closeMobileDrawers();
                this.renderEverything();
            });

            document.getElementById('openCreateCalModalBtn')?.addEventListener('click', () => this.openCalendarModal());
            document.getElementById('emptyCreateCalBtn')?.addEventListener('click', () => this.openCalendarModal());
            document.getElementById('openJoinModalBtn')?.addEventListener('click', () => this.openJoinModal());
            document.getElementById('emptyJoinCalBtn')?.addEventListener('click', () => this.openJoinModal());

            document.getElementById('openCalSettingsBtn')?.addEventListener('click', () => {
                const cal = this.getActiveCalendar();
                if (cal) this.openCalendarModal(cal);
            });

            document.getElementById('quickCopyCodeBtn')?.addEventListener('click', () => {
                const cal = this.getActiveCalendar();
                if (cal) this.copyText(cal.formatted_share_code, `Share code ${cal.formatted_share_code} copied!`);
            });

            document.getElementById('openShareModalBtn')?.addEventListener('click', () => this.openShareModal());
            document.getElementById('modalCopyCodeBtn')?.addEventListener('click', () => {
                const cal = this.getActiveCalendar();
                if (cal) this.copyText(cal.formatted_share_code, `Share code ${cal.formatted_share_code} copied!`);
            });
            document.getElementById('modalCopyLinkBtn')?.addEventListener('click', () => {
                const link = document.getElementById('modalInviteLink').value;
                this.copyText(link, 'Invite link copied!');
            });
            document.getElementById('nativeShareBtn')?.addEventListener('click', () => this.handleNativeShare());

            // Calendar & Join forms
            document.getElementById('calendarForm')?.addEventListener('submit', (e) => this.handleCalendarFormSubmit(e));
            document.getElementById('regenCodeBtn')?.addEventListener('click', () => this.handleRegenerateCode());
            document.getElementById('deleteCalBtn')?.addEventListener('click', () => this.handleDeleteCalendar());
            document.getElementById('leaveCalBtn')?.addEventListener('click', () => this.handleLeaveCalendar());

            document.getElementById('joinCodeInput')?.addEventListener('input', (e) => {
                clearTimeout(this.joinPreviewTimer);
                const val = e.target.value;
                this.joinPreviewTimer = setTimeout(() => this.previewJoinCode(val), 260);
            });
            document.getElementById('joinForm')?.addEventListener('submit', (e) => this.handleJoinSubmit(e));

            // Toolbar controls
            document.getElementById('prevPeriodBtn')?.addEventListener('click', () => this.stepPeriod(-1));
            document.getElementById('nextPeriodBtn')?.addEventListener('click', () => this.stepPeriod(1));
            document.getElementById('todayBtn')?.addEventListener('click', () => this.jumpToToday());

            document.querySelectorAll('.view-btn').forEach(btn => {
                btn.addEventListener('click', () => {
                    document.querySelectorAll('.view-btn').forEach(b => b.classList.remove('active'));
                    btn.classList.add('active');
                    this.viewMode = btn.dataset.view;
                    this.renderToolbarHeading();
                    this.renderCalendarCanvas();
                });
            });

            document.querySelectorAll('#categoryFilterBar .cat-pill').forEach(btn => {
                btn.addEventListener('click', () => {
                    document.querySelectorAll('#categoryFilterBar .cat-pill').forEach(b => b.classList.remove('active'));
                    btn.classList.add('active');
                    this.categoryFilter = btn.dataset.cat;
                    this.renderCalendarCanvas();
                    this.renderInspector();
                });
            });

            document.getElementById('searchInput')?.addEventListener('input', (e) => {
                this.searchQuery = e.target.value;
                this.renderCalendarCanvas();
                this.renderInspector();
            });

            // Events & Quick Reminders
            document.getElementById('newEventPrimaryBtn')?.addEventListener('click', () => {
                this.closeMobileDrawers();
                this.openEventModal();
            });
            document.getElementById('openImportModalSidebarBtn')?.addEventListener('click', () => {
                this.openImportModal();
            });
            document.getElementById('openImportModalToolbarBtn')?.addEventListener('click', () => {
                this.openImportModal();
            });
            document.getElementById('aiPromoTryBtn')?.addEventListener('click', () => {
                this.openImportModal();
            });
            document.getElementById('aiPromoDismissBtn')?.addEventListener('click', () => {
                localStorage.setItem('calindar_ai_promo_dismissed', '1');
                this.updateAiPromoBanner();
            });
            document.getElementById('switchToImportFromEventBtn')?.addEventListener('click', () => {
                this.closeModal('eventModal');
                this.openImportModal();
            });

            // AI Schedule Import Modal Controls
            document.getElementById('storedImportsSelect')?.addEventListener('change', (e) => {
                const val = e.target.value;
                this.loadStoredImportDocument(val ? Number(val) : null);
            });
            document.getElementById('uploadAnotherDocBtn')?.addEventListener('click', () => this.resetImportWorkspaceToUpload());
            document.getElementById('deleteStoredDocBtn')?.addEventListener('click', () => this.deleteActiveStoredImportDoc());

            const importDropzone = document.getElementById('importDropzone');
            const importFileInput = document.getElementById('importFileInput');
            importFileInput?.addEventListener('change', (e) => {
                const file = e.target.files?.[0];
                if (file) this.handleScheduleFileSelected(file);
            });
            if (importDropzone) {
                ['dragenter', 'dragover'].forEach(evName => {
                    importDropzone.addEventListener(evName, (e) => {
                        e.preventDefault();
                        e.stopPropagation();
                        importDropzone.classList.add('dragover');
                    });
                });
                ['dragleave', 'drop'].forEach(evName => {
                    importDropzone.addEventListener(evName, (e) => {
                        e.preventDefault();
                        e.stopPropagation();
                        importDropzone.classList.remove('dragover');
                    });
                });
                importDropzone.addEventListener('drop', (e) => {
                    const file = e.dataTransfer?.files?.[0];
                    if (file) this.handleScheduleFileSelected(file);
                });
            }

            document.getElementById('reanalyzeDocBtn')?.addEventListener('click', () => this.reanalyzeActiveImportDoc());
            document.getElementById('saveLegendTimesBtn')?.addEventListener('click', () => this.handleSaveLegendTimes(false));
            document.getElementById('importPersonSelect')?.addEventListener('change', () => this.handleImportPersonChanged(false));
            document.getElementById('rescanPersonBtn')?.addEventListener('click', () => this.handleImportPersonChanged(true));
            document.getElementById('importHideSkippedCheck')?.addEventListener('change', () => this.renderImportedPersonSchedule());
            document.getElementById('commitImportBtn')?.addEventListener('click', () => this.handleCommitImportedSchedule());
            document.getElementById('mobileFabAddBtn')?.addEventListener('click', () => {
                this.closeMobileDrawers();
                this.openEventModal();
            });
            document.getElementById('addOnSelectedDayBtn')?.addEventListener('click', () => this.openEventModal(null, this.selectedDate));
            document.getElementById('eventAllDayCheck')?.addEventListener('change', () => this.syncEventFormControls('allday'));
            document.getElementById('eventRecurrenceSelect')?.addEventListener('change', () => this.syncEventFormControls('recurrence'));
            document.getElementById('eventReminderSelect')?.addEventListener('change', () => this.updateReminderPreviewHint());
            document.getElementById('eventAlarmModeCheck')?.addEventListener('change', () => this.updateReminderPreviewHint());

            document.getElementById('eventStartDate')?.addEventListener('change', () => {
                this.syncEventFormControls('start');
            });
            document.getElementById('eventStartTime')?.addEventListener('change', () => {
                this.syncEventFormControls('start');
            });
            document.getElementById('eventEndDate')?.addEventListener('change', () => {
                this.syncEventFormControls('end');
            });
            document.getElementById('eventEndTime')?.addEventListener('change', () => {
                this.syncEventFormControls('end');
            });

            document.getElementById('eventForm')?.addEventListener('submit', (e) => this.handleEventSubmit(e));
            document.getElementById('deleteEventBtn')?.addEventListener('click', () => this.handleDeleteEvent());

            document.getElementById('toggleNoteDueBtn')?.addEventListener('click', () => {
                const box = document.getElementById('quickNoteOptions');
                box.hidden = !box.hidden;
                if (!box.hidden) {
                    const dueInput = document.getElementById('quickNoteDue');
                    if (dueInput) {
                        dueInput.min = toDateTimeLocalValue(new Date(Date.now() + 60000));
                    }
                }
            });
            document.getElementById('quickNoteForm')?.addEventListener('submit', (e) => this.handleAddNote(e));
            document.getElementById('clearCompletedNotesBtn')?.addEventListener('click', () => this.clearCompletedNotes());

            // Mobile Bottom Navigation Bar & Drawers
            document.querySelectorAll('#mobileBottomNav .mob-nav-btn').forEach(btn => {
                btn.addEventListener('click', () => {
                    const target = btn.dataset.mobNav;
                    if (target === 'calendar') {
                        this.closeMobileDrawers();
                    } else if (target === 'today') {
                        this.jumpToToday();
                    } else if (target === 'reminders') {
                        const isOpen = document.getElementById('rightPanel').classList.contains('open');
                        if (isOpen) this.closeMobileDrawers();
                        else this.openRightDrawer();
                    } else if (target === 'spaces') {
                        const isOpen = document.getElementById('leftSidebar').classList.contains('open');
                        if (isOpen) this.closeMobileDrawers();
                        else this.openLeftDrawer();
                    }
                });
            });

            document.getElementById('openSidebarBtn')?.addEventListener('click', () => this.openLeftDrawer());
            document.getElementById('closeSidebarBtn')?.addEventListener('click', () => this.closeMobileDrawers());
            document.getElementById('toggleRightPanelBtn')?.addEventListener('click', () => {
                const isOpen = document.getElementById('rightPanel').classList.contains('open');
                if (isOpen) this.closeMobileDrawers();
                else this.openRightDrawer();
            });
            document.getElementById('closeRightPanelBtn')?.addEventListener('click', () => this.closeMobileDrawers());
            document.getElementById('sidebarBackdrop')?.addEventListener('click', () => this.closeMobileDrawers());

            // Modal close handlers
            document.querySelectorAll('[data-close]').forEach(btn => {
                btn.addEventListener('click', () => this.closeModal(btn.dataset.close));
            });
            document.querySelectorAll('.modal-backdrop').forEach(backdrop => {
                backdrop.addEventListener('click', (e) => {
                    if (e.target === backdrop && backdrop.id !== 'confirmModal') {
                        backdrop.hidden = true;
                    }
                });
            });

            // Custom confirm dialog
            document.getElementById('confirmCancelBtn')?.addEventListener('click', () => this.resolveConfirm(false));
            document.getElementById('confirmOkBtn')?.addEventListener('click', () => this.resolveConfirm(true));

            // Keyboard shortcuts
            document.addEventListener('keydown', (e) => {
                if (e.key === 'Escape') {
                    const alarmModal = document.getElementById('ringingAlarmModal');
                    if (alarmModal && !alarmModal.hidden) {
                        this.handleStopRingingAlarm();
                        return;
                    }
                    if (!document.getElementById('confirmModal').hidden) {
                        this.resolveConfirm(false);
                        return;
                    }
                    const openModals = [...document.querySelectorAll('.modal-backdrop:not([hidden])')];
                    if (openModals.length > 0) {
                        openModals[openModals.length - 1].hidden = true;
                        return;
                    }
                    this.closeMobileDrawers();
                    return;
                }

                if (!this.user) return;
                const tag = (e.target.tagName || '').toLowerCase();
                if (tag === 'input' || tag === 'textarea' || tag === 'select' || e.target.isContentEditable) {
                    return;
                }
                if (document.querySelector('.modal-backdrop:not([hidden])')) return;

                if (e.key === 'n' || e.key === 'N') {
                    e.preventDefault();
                    this.openEventModal();
                } else if (e.key === 'i' || e.key === 'I') {
                    e.preventDefault();
                    this.openImportModal();
                } else if (e.key === 't' || e.key === 'T') {
                    e.preventDefault();
                    this.jumpToToday();
                } else if (e.key === '/') {
                    e.preventDefault();
                    document.getElementById('searchInput')?.focus();
                }
            });
        }
    }

    function bootCalindar() {
        if (window.calindar) return;
        window.calindar = new CalindarApp();

        if ('serviceWorker' in navigator) {
            navigator.serviceWorker.register('/sw.js', { scope: '/' })
                .then((reg) => {
                    if (reg.waiting) {
                        reg.waiting.postMessage({ type: 'SKIP_WAITING' });
                    }
                    reg.addEventListener('updatefound', () => {
                        const nw = reg.installing;
                        if (!nw) return;
                        nw.addEventListener('statechange', () => {
                            if (nw.state === 'installed' && navigator.serviceWorker.controller) {
                                nw.postMessage({ type: 'SKIP_WAITING' });
                            }
                        });
                    });
                    return reg.update().catch(() => {});
                })
                .catch(() => {});
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', bootCalindar);
    } else {
        bootCalindar();
    }
})();
