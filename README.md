# Calindar

A lightweight, installable Progressive Web App (PWA) for shared partner calendars and reminders. Create shared spaces, invite your significant other with an 8-character share code or native mobile share link, coordinate future schedules across phones, tablets, and desktop, and receive encrypted lock-screen Web Push alerts right on time.

## Key Features

- **Mobile, Tablet & Desktop PWA**:
  - Installable on **iOS / iPadOS** (*Add to Home Screen* with full safe-area & `100dvh` viewport support), **Android** (separate `any` and `maskable` icons + app shortcuts), and **Desktop**.
  - Thumb-friendly mobile bottom navigation bar, compact phone Month view with inline selected-day timeline, native bottom-sheet modals, horizontal swipe navigation, and OS share sheet integration (`navigator.share`).
  - SHA-256 content-hashed assets (`/static/v/<hash>/...`), offline shell caching via `/sw.js`, and automatic local schedule snapshots for offline browsing.
- **Lock-Screen Web Push & Exact-Time Reminder Alerts**:
  - Encrypted RFC 8291 / VAPID Web Push notifications (`Urgency: high`) wake subscribed Android, iPhone/iPad (Home Screen PWA), and desktop devices at the exact selected **Reminder Alert** time (`At time of event`, `1m`, `5m`, `10m`, `15m`, `30m`, `1h`, `2h`, or `1 day before`).
  - Instant partner push alerts whenever your partner joins a shared calendar, schedules/updates/removes an event, or adds a shared reminder.
  - Multi-layer cloud scheduling via Vercel Queues (`api/queue_reminders.py`), warm Fluid Compute timers, and a 6-hour Vercel Schedule sweep for long-horizon/recurring plans.
- **Instant Share Codes & Invite Links**: Unambiguous 8-character share codes (`ABCD-1234`) and direct `/join/<code>` links with live preview, code rotation, and ownership transfer.
- **Future-Aligned Scheduling & Shared Reminders**:
  - Future-only chronological validation across single-day, all-day, multi-day, and recurring (`daily`, `weekly`, `monthly`, `yearly`) events across **Month**, **Week**, and **Agenda** views.
  - Color-coded categories, creator attribution, RFC 5545 **`.ics` export**, and a synced **Shared Reminders** checklist with optional future due-time alerts.
- **Production Hardened**:
  - Werkzeug password hashing, 30-day rolling `HttpOnly` sessions, device push cleanup on sign-out, strict calendar membership authorization, same-origin CSRF mutation checks, sliding-window auth/share-code rate limiting, security headers (`HSTS`, `X-Frame-Options`, `nosniff`, `Permissions-Policy`), and `ProxyFix` reverse-proxy support.

## Project Structure

```text
calindar/
├── api/
│   ├── index.py               # Vercel Serverless Python WSGI entrypoint
│   └── queue_reminders.py     # Private Vercel Queue (queue/v2beta) push consumer
├── app/
│   ├── __init__.py            # Flask + SQLAlchemy + Socket.IO + SHA-256 asset hashing
│   ├── blob_sync.py           # Serverless SQLite persistence via private Vercel Blob
│   ├── models.py              # User, Calendar, UserCalendar, Event, SharedNote, PushSubscription
│   ├── push_service.py        # VAPID Web Push sender, timezone math & queue scheduler
│   ├── security.py            # Rate limiter, CSRF origin check, security headers
│   ├── socket_events.py       # Real-time room sync & live partner presence
│   ├── api/
│   │   ├── auth_utils.py      # Session auth & membership guards
│   │   ├── user_routes.py     # Register, login, logout (with device push cleanup), profile
│   │   ├── calendar_routes.py # Calendars, workspace bundle, share codes, members, .ics export
│   │   ├── event_routes.py    # Future-validated events & shared quick reminders endpoints
│   │   └── push_routes.py     # VAPID public key, device push subscription & test push API
│   └── main/
│       └── routes.py          # App shell, versioned assets, invite redirects, /sw.js, /manifest.json
├── static/
│   ├── css/style.css          # Responsive mobile/tablet/desktop styles (light & dark)
│   ├── js/app.js              # SPA calendar engine, Web Push manager, offline cache & swipe UI
│   ├── icons/                 # Standard, maskable, Apple touch (180px) & favicon PNGs
│   └── sw.js                  # Web Push + offline-capable PWA service worker
├── templates/
│   └── index.html             # Responsive PWA HTML shell
├── tests/
│   └── test_app.py            # Automated API, security, chronology, Web Push & sync test suite
├── app.py                     # Local / WebSocket server entry point
├── config.py                  # Environment, database & VAPID configuration
├── gunicorn.conf.py           # Production Gunicorn threaded worker config
├── Dockerfile / Procfile      # Container & PaaS deployment definitions
├── vercel.json                # Vercel Functions, Queues trigger & Schedules config
└── requirements.txt           # Python dependencies
```

## Local Development

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

python app.py
```

Run the automated test suite:

```bash
python -m unittest discover -s tests -v
```

## Production Deployment

> **Important**: Web Push and PWA installation require **HTTPS** in production (or `http://127.0.0.1` locally).

### Option A: Vercel (Serverless + Vercel Blob + Vercel Queues)

`vercel.json`, `api/index.py`, and `api/queue_reminders.py` are pre-configured for zero-step GitHub deployments on Vercel:
1. Set `SECRET_KEY`, `VAPID_PUBLIC_KEY`, and `VAPID_PRIVATE_KEY` in Vercel Project Environment Variables.
2. Attach a private **Vercel Blob** store (`BLOB_READ_WRITE_TOKEN`) for zero-config SQLite snapshot persistence across serverless instances—or attach PostgreSQL (`POSTGRES_URL` / `DATABASE_URL`), which `config.py` detects automatically.

### Option B: Gunicorn / Docker (VPS / Render / Railway / Fly.io)

```bash
docker build -t calindar .
docker run -d \
  --name calindar \
  -p 5000:5000 \
  -e SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')" \
  -e SESSION_COOKIE_SECURE=true \
  -v calindar_data:/srv/calindar/instance \
  calindar
```
