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
        const ampm = h >= 12 ? 'p' : 'a';
        const h12 = h % 12 || 12;
        return m === 0 ? `${h12}${ampm}` : `${h12}:${pad2(m)}${ampm}`;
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
            this.confirmResolver = null;
            this.usernameCheckTimer = null;
            this.joinPreviewTimer = null;

            this.deferredInstallPrompt = null;
            this.pendingShortcutAction = null;

            this.initTheme();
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

        updateBellUI() {
            const btn = document.getElementById('notifToggleBtn');
            if (!btn) return;
            const granted = ('Notification' in window) && Notification.permission === 'granted' &&
                localStorage.getItem('calindar_notif_muted') !== '1';
            btn.classList.toggle('active-bell', granted);
            btn.innerHTML = granted
                ? '<i class="fa-solid fa-bell"></i>'
                : '<i class="fa-regular fa-bell"></i>';
            btn.title = granted
                ? 'Reminder alerts active (tap to mute)'
                : 'Tap to enable reminder notifications';
        }

        async toggleNotifications() {
            if (!('Notification' in window)) {
                this.toast('System notifications unavailable — in-app reminder banners remain active.', 'info');
                return;
            }
            if (Notification.permission === 'granted') {
                const muted = localStorage.getItem('calindar_notif_muted') === '1';
                localStorage.setItem('calindar_notif_muted', muted ? '0' : '1');
                this.updateBellUI();
                this.toast(muted ? 'Reminder alerts enabled' : 'System notifications muted', 'success');
                return;
            }
            if (Notification.permission === 'denied') {
                this.toast('Notifications are blocked in your browser/OS settings.', 'error');
                return;
            }
            const perm = await Notification.requestPermission();
            if (perm === 'granted') {
                localStorage.setItem('calindar_notif_muted', '0');
                this.toast('Reminder notifications enabled!', 'success');
            }
            this.updateBellUI();
        }

        // ---------------------------------------------------------------------
        // PWA Install Prompt, iOS Detection & Offline Resilience
        // ---------------------------------------------------------------------

        isStandaloneMode() {
            return (
                window.matchMedia?.('(display-mode: standalone)').matches ||
                window.navigator.standalone === true
            );
        }

        isIosSafari() {
            const ua = window.navigator.userAgent || '';
            const isIOS = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
            return isIOS && !this.isStandaloneMode();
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

            if (joinCode || action || params.get('source')) {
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

        async api(url, options = {}) {
            const opts = {
                credentials: 'same-origin',
                headers: {
                    'Content-Type': 'application/json',
                    'X-Requested-With': 'CalindarPWA',
                    ...(options.headers || {}),
                },
                ...options,
            };
            if (opts.body && typeof opts.body !== 'string') {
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
                const err = new Error(msg);
                err.status = res.status;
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

        async handleDemoLogin(persona = 'maya') {
            try {
                const res = await this.api('/api/auth/demo', {
                    method: 'POST',
                    body: { persona },
                });
                await this.enterWorkspace(res.user);
                this.toast(`Viewing live partner demo as ${res.user.display_name}`, 'success');
            } catch (err) {
                this.toast(err.message, 'error');
            }
        }

        async handleLogout() {
            try {
                await this.api('/api/auth/logout', { method: 'POST' });
            } catch {
                // ignore
            }
            localStorage.removeItem('calindar_last_user');
            this.user = null;
            this.calendars = [];
            this.events = [];
            this.notes = [];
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
            }

            this.startReminderEngine();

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
            try {
                const [calendars, events, notes] = await Promise.all([
                    this.api('/api/calendars'),
                    this.api('/api/events'),
                    this.api('/api/notes'),
                ]);
                this.calendars = calendars;
                this.events = events;
                this.notes = notes;

                for (const cal of calendars) {
                    if (Array.isArray(cal.online_user_ids)) {
                        this.presenceByCal[cal.id] = new Set(cal.online_user_ids);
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

            this.socket = io({ transports: ['websocket', 'polling'] });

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
                this.upsertEventLocal(data.event);
                if (data.actor_id !== this.user?.id) {
                    this.toast(`${data.actor_name || 'Partner'} added "${data.event.title}"`, 'info');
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
        }

        removeEventLocal(eventId) {
            this.events = this.events.filter(e => e.id !== eventId);
            this.recomputeCalendarCounts();
            this.saveOfflineSnapshot();
            this.renderEverything();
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
                            <button type="button" class="day-quick-add" data-quick-add="${dateIso}" title="Add event on ${dateIso}">
                                <i class="fa-solid fa-plus"></i>
                            </button>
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
                        <button type="button" class="btn btn-subtle btn-sm" id="mobileInlineAddBtn">
                            <i class="fa-solid fa-plus"></i> Add Plan
                        </button>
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
                            <button type="button" class="icon-btn-sm" data-quick-add="${dateIso}" title="Add event">
                                <i class="fa-solid fa-plus"></i>
                            </button>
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
                            <button type="button" class="text-btn" data-quick-add="${dateKey}">+ Add</button>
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
                            dueStr = `<span class="note-due-pill"><i class="fa-regular fa-bell"></i> ${SHORT_MONTHS[dt.getMonth()]} ${dt.getDate()}, ${formatReadableTime(dt)}</span>`;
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

            try {
                if (idVal) {
                    const updated = await this.api(`/api/calendars/${idVal}`, {
                        method: 'PATCH',
                        body: { name, description, emoji, color },
                    });
                    const idx = this.calendars.findIndex(c => c.id === updated.id);
                    if (idx >= 0) this.calendars[idx] = updated;
                    this.closeModal('calendarModal');
                    await this.refreshAllData();
                    this.toast('Calendar updated', 'success');
                } else {
                    const created = await this.api('/api/calendars', {
                        method: 'POST',
                        body: { name, description, emoji, color },
                    });
                    this.calendars.push(created);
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
        }

        async handleRegenerateCode() {
            const cal = this.getActiveCalendar();
            if (!cal) return;
            const ok = await this.confirmDialog(
                'Generate New Share Code?',
                'The previous 8-character code and invite link will stop working for new invites. Current members stay connected.'
            );
            if (!ok) return;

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
        }

        async handleDeleteCalendar() {
            const cal = this.getActiveCalendar();
            if (!cal) return;
            const ok = await this.confirmDialog(
                `Delete "${cal.name}"?`,
                'This permanently deletes the calendar, its events, and shared reminders for all members.'
            );
            if (!ok) return;

            try {
                await this.api(`/api/calendars/${cal.id}`, { method: 'DELETE' });
                this.closeModal('calendarModal');
                await this.refreshAllData();
                if (this.socket) this.socket.emit('sync_rooms');
                this.toast(`Deleted "${cal.name}"`, 'info');
            } catch (err) {
                this.toast(err.message, 'error');
            }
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

            try {
                await this.api(`/api/calendars/${cal.id}/leave`, { method: 'DELETE' });
                this.closeModal('calendarModal');
                await this.refreshAllData();
                if (this.socket) this.socket.emit('sync_rooms');
                this.toast(`Left "${cal.name}"`, 'info');
            } catch (err) {
                this.toast(err.message, 'error');
            }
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

            const baseDate = defaultDate || this.selectedDate || new Date();
            if (isEdit) {
                const st = parseLocalISO(existing.start_time);
                const et = parseLocalISO(existing.end_time);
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
                document.getElementById('eventReminderSelect').value = String(existing.reminder_minutes ?? 15);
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
                document.getElementById('eventTitleInput').value = '';
                document.getElementById('eventCategorySelect').value = 'together';
                document.getElementById('eventAllDayCheck').checked = false;
                document.getElementById('eventStartDate').value = toDateInputValue(baseDate);
                document.getElementById('eventEndDate').value = toDateInputValue(baseDate);
                const nextHour = Math.min(22, Math.max(9, new Date().getHours() + 1));
                document.getElementById('eventStartTime').value = `${pad2(nextHour)}:00`;
                document.getElementById('eventEndTime').value = `${pad2(nextHour + 1)}:00`;
                document.getElementById('eventRecurrenceSelect').value = 'none';
                document.getElementById('eventRecurrenceUntil').value = '';
                document.getElementById('eventReminderSelect').value = '15';
                document.getElementById('eventLocationInput').value = '';
                document.getElementById('eventDescInput').value = '';
                document.getElementById('eventMetaAttribution').hidden = true;
            }

            this.syncEventFormControls();
            this.openModal('eventModal');
        }

        syncEventFormControls() {
            const allDay = document.getElementById('eventAllDayCheck').checked;
            document.getElementById('eventStartTime').hidden = allDay;
            document.getElementById('eventEndTime').hidden = allDay;

            const rec = document.getElementById('eventRecurrenceSelect').value;
            document.getElementById('recurrenceUntilField').hidden = rec === 'none';
        }

        async handleEventSubmit(e) {
            e.preventDefault();
            const idVal = document.getElementById('eventFormId').value;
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
            const location = document.getElementById('eventLocationInput').value.trim();
            const description = document.getElementById('eventDescInput').value.trim();

            const start_time = all_day ? `${startDate}T00:00:00` : `${startDate}T${startTime}:00`;
            const end_time = all_day ? `${endDate}T23:59:59` : `${endDate}T${endTime}:00`;

            if (parseLocalISO(end_time) < parseLocalISO(start_time)) {
                this.toast('End date/time must be after start date/time', 'error');
                return;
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
                location,
                description,
            };

            try {
                if (idVal) {
                    const updated = await this.api(`/api/events/${idVal}`, { method: 'PUT', body });
                    this.upsertEventLocal(updated);
                    this.closeModal('eventModal');
                    this.toast('Event updated', 'success');
                } else {
                    const created = await this.api('/api/events', { method: 'POST', body });
                    this.upsertEventLocal(created);
                    this.closeModal('eventModal');
                    this.toast('Event scheduled!', 'success');
                }
            } catch (err) {
                this.toast(err.message, 'error');
            }
        }

        async handleDeleteEvent() {
            const idVal = Number(document.getElementById('eventFormId').value);
            if (!idVal) return;
            const ev = this.events.find(e => e.id === idVal);
            const ok = await this.confirmDialog(
                'Delete Event?',
                `Remove "${ev ? ev.title : 'this event'}" from the shared calendar?`
            );
            if (!ok) return;

            try {
                await this.api(`/api/events/${idVal}`, { method: 'DELETE' });
                this.removeEventLocal(idVal);
                this.closeModal('eventModal');
                this.toast('Event deleted', 'info');
            } catch (err) {
                this.toast(err.message, 'error');
            }
        }

        // ---------------------------------------------------------------------
        // Shared Quick Reminders (Notes)
        // ---------------------------------------------------------------------

        async handleAddNote(e) {
            e.preventDefault();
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

            try {
                const created = await this.api(`/api/calendars/${calId}/notes`, {
                    method: 'POST',
                    body: {
                        text,
                        due_at: dueVal ? `${dueVal}:00` : null,
                    },
                });
                this.upsertNoteLocal(created);
                input.value = '';
                document.getElementById('quickNoteDue').value = '';
                document.getElementById('quickNoteOptions').hidden = true;
            } catch (err) {
                this.toast(err.message, 'error');
            }
        }

        async toggleNote(noteId) {
            const note = this.notes.find(n => n.id === noteId);
            if (!note) return;
            try {
                const updated = await this.api(`/api/notes/${noteId}`, {
                    method: 'PATCH',
                    body: { completed: !note.completed },
                });
                this.upsertNoteLocal(updated);
            } catch (err) {
                this.toast(err.message, 'error');
            }
        }

        async deleteNote(noteId) {
            try {
                await this.api(`/api/notes/${noteId}`, { method: 'DELETE' });
                this.notes = this.notes.filter(n => n.id !== noteId);
                this.recomputeCalendarCounts();
                this.saveOfflineSnapshot();
                this.renderEverything();
            } catch (err) {
                this.toast(err.message, 'error');
            }
        }

        async clearCompletedNotes() {
            const targetCals = this.activeCalendarId !== 'all'
                ? [this.activeCalendarId]
                : [...new Set(this.notes.filter(n => n.completed).map(n => n.calendar_id))];

            try {
                await Promise.all(
                    targetCals.map(cid => this.api(`/api/calendars/${cid}/notes/completed`, { method: 'DELETE' }))
                );
                this.notes = this.notes.filter(n => !targetCals.includes(n.calendar_id) || !n.completed);
                this.saveOfflineSnapshot();
                this.renderEverything();
            } catch (err) {
                this.toast(err.message, 'error');
            }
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
            if (new_password) {
                body.current_password = current_password;
                body.new_password = new_password;
            }

            try {
                const res = await this.api('/api/auth/profile', { method: 'PATCH', body });
                this.user = res.user;
                this.renderUserFooter();
                await this.refreshAllData();
                this.closeModal('profileModal');
                this.toast('Profile saved', 'success');
            } catch (err) {
                this.toast(err.message, 'error');
            }
        }

        // ---------------------------------------------------------------------
        // Smart Mobile & Desktop Reminder Engine (Service Worker Compatible)
        // ---------------------------------------------------------------------

        startReminderEngine() {
            this.stopReminderEngine();
            this.checkDueReminders();
            this.reminderTimer = setInterval(() => this.checkDueReminders(), 15000);
        }

        stopReminderEngine() {
            if (this.reminderTimer) {
                clearInterval(this.reminderTimer);
                this.reminderTimer = null;
            }
        }

        getFiredMap() {
            try {
                return JSON.parse(localStorage.getItem('calindar_fired_v2') || '{}');
            } catch {
                return {};
            }
        }

        markReminderFired(key) {
            const map = this.getFiredMap();
            map[key] = Date.now();
            const cutoff = Date.now() - 7 * 86400000;
            for (const [k, ts] of Object.entries(map)) {
                if (ts < cutoff) delete map[k];
            }
            localStorage.setItem('calindar_fired_v2', JSON.stringify(map));
        }

        checkDueReminders() {
            if (!this.user) return;
            const now = new Date();
            const horizon = new Date(now.getTime() + 26 * 3600 * 1000);
            const fired = this.getFiredMap();

            const occs = expandEventsForRange(this.events, new Date(now.getTime() - 10 * 60000), horizon);
            for (const occ of occs) {
                if (!occ.reminder_minutes || occ.reminder_minutes <= 0) continue;
                const triggerMs = occ.occurrenceStart.getTime() - occ.reminder_minutes * 60000;
                const key = `ev_${occ.occurrenceKey}_${occ.reminder_minutes}`;
                if (fired[key]) continue;

                if (now.getTime() >= triggerMs && now.getTime() <= occ.occurrenceStart.getTime() + 5 * 60000) {
                    const minsLeft = Math.max(0, Math.round((occ.occurrenceStart.getTime() - now.getTime()) / 60000));
                    const body = minsLeft <= 0
                        ? `Starting now (${occ.calendar_name})`
                        : `Starts in ${minsLeft} min · ${formatReadableTime(occ.occurrenceStart)}`;
                    this.fireAlert(`🔔 ${occ.title}`, body, key);
                    this.markReminderFired(key);
                }
            }

            for (const note of this.notes) {
                if (note.completed || !note.due_at) continue;
                const due = parseLocalISO(note.due_at);
                if (!due) continue;
                const key = `note_${note.id}_${due.getTime()}`;
                if (fired[key]) continue;
                if (now.getTime() >= due.getTime() && now.getTime() <= due.getTime() + 10 * 60000) {
                    this.fireAlert('🔔 Shared Reminder', `${note.text} (${note.calendar_name})`, key);
                    this.markReminderFired(key);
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
                    // Use ServiceWorker showNotification first (required on Android Chrome PWAs!)
                    if ('serviceWorker' in navigator) {
                        const reg = await navigator.serviceWorker.getRegistration();
                        if (reg && reg.showNotification) {
                            await reg.showNotification(title, {
                                body: message,
                                icon: '/static/icons/icon-192x192.png',
                                badge: '/static/icons/icon-192x192.png',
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
                const ctx = new Ctx();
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

        bindUI() {
            this.bindSwipeGestures();

            // Theme, Notifications & PWA Install
            document.getElementById('themeToggleBtn')?.addEventListener('click', () => this.toggleTheme());
            document.getElementById('authThemeToggle')?.addEventListener('click', () => this.toggleTheme());
            document.getElementById('notifToggleBtn')?.addEventListener('click', () => this.toggleNotifications());
            document.getElementById('installPwaBtn')?.addEventListener('click', () => this.triggerInstallFlow());
            document.getElementById('authInstallBtn')?.addEventListener('click', () => this.triggerInstallFlow());

            // Auth tabs & forms
            document.getElementById('tabLogin')?.addEventListener('click', () => this.switchAuthTab('login'));
            document.getElementById('tabRegister')?.addEventListener('click', () => this.switchAuthTab('register'));
            document.getElementById('loginForm')?.addEventListener('submit', (e) => this.handleLogin(e));
            document.getElementById('registerForm')?.addEventListener('submit', (e) => this.handleRegister(e));
            document.querySelectorAll('[data-demo-persona]').forEach(btn => {
                btn.addEventListener('click', () => this.handleDemoLogin(btn.dataset.demoPersona));
            });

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
            document.getElementById('mobileFabAddBtn')?.addEventListener('click', () => {
                this.closeMobileDrawers();
                this.openEventModal();
            });
            document.getElementById('addOnSelectedDayBtn')?.addEventListener('click', () => this.openEventModal(null, this.selectedDate));
            document.getElementById('eventAllDayCheck')?.addEventListener('change', () => this.syncEventFormControls());
            document.getElementById('eventRecurrenceSelect')?.addEventListener('change', () => this.syncEventFormControls());

            document.getElementById('eventStartDate')?.addEventListener('change', (e) => {
                const endInput = document.getElementById('eventEndDate');
                if (endInput.value < e.target.value) {
                    endInput.value = e.target.value;
                }
            });
            document.getElementById('eventStartTime')?.addEventListener('change', (e) => {
                const sDate = document.getElementById('eventStartDate').value;
                const eDate = document.getElementById('eventEndDate').value;
                const eTimeInput = document.getElementById('eventEndTime');
                if (sDate === eDate && eTimeInput.value <= e.target.value) {
                    const [hh, mm] = e.target.value.split(':').map(Number);
                    const nextH = Math.min(23, hh + 1);
                    eTimeInput.value = `${pad2(nextH)}:${pad2(mm)}`;
                }
            });

            document.getElementById('eventForm')?.addEventListener('submit', (e) => this.handleEventSubmit(e));
            document.getElementById('deleteEventBtn')?.addEventListener('click', () => this.handleDeleteEvent());

            document.getElementById('toggleNoteDueBtn')?.addEventListener('click', () => {
                const box = document.getElementById('quickNoteOptions');
                box.hidden = !box.hidden;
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
                .then((reg) => reg.update().catch(() => {}))
                .catch(() => {});
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', bootCalindar);
    } else {
        bootCalindar();
    }
})();
