# Calindar

A lightweight, installable Progressive Web App (PWA) for shared partner calendars and reminders. Create shared spaces, invite your significant other with an 8-character share code or native mobile share link, coordinate schedules across phones, tablets, and desktop, and keep a real-time synced reminder checklist.

## Key Features

- **Mobile, Tablet & Desktop PWA**:
  - Installable on **iOS / iPadOS** (*Add to Home Screen* with full safe-area & `100dvh` viewport support), **Android** (separate `any` and `maskable` icons + app shortcuts), and **Desktop**.
  - Thumb-friendly mobile bottom navigation bar, compact phone Month view with inline selected-day timeline, native bottom-sheet modals, horizontal swipe navigation, and OS share sheet integration (`navigator.share`).
  - Offline shell & runtime asset caching via `/sw.js` plus automatic local schedule snapshots for offline browsing.
- **Instant Share Codes & Invite Links**: Unambiguous 8-character share codes (`ABCD-1234`) and direct `/join/<code>` links with live preview, code rotation, and ownership transfer.
- **Real-Time WebSocket Sync & Presence**: Instant updates when either partner adds/edits an event, checks off a reminder, or joins a space—complete with live online presence dots.
- **Rich Scheduling & Shared Reminders**:
  - Single-day, all-day, and multi-day events across **Month**, **Week**, and **Agenda** views.
  - Built-in recurrence (`daily`, `weekly`, `monthly`, `yearly`), color-coded categories, creator attribution, and RFC 5545 **`.ics` export**.
  - Synced **Shared Reminders** checklist with optional due-time alerts and Service Worker notifications.
- **Production Hardened**:
  - Werkzeug password hashing, strict calendar membership authorization, same-origin CSRF mutation checks, sliding-window auth/share-code rate limiting, security headers (`HSTS`, `X-Frame-Options`, `nosniff`, `Permissions-Policy`), `ProxyFix` reverse-proxy support, SQLite WAL concurrency tuning, and PostgreSQL compatibility.

## Project Structure

```text
calindar/
├── api/
│   └── index.py               # Vercel Serverless Python WSGI entrypoint
├── app/
│   ├── __init__.py            # Flask + SQLAlchemy (WAL) + Socket.IO + ProxyFix factory
│   ├── models.py              # User, Calendar, UserCalendar, Event, SharedNote
│   ├── security.py            # Rate limiter, CSRF origin check, security headers
│   ├── socket_events.py       # Real-time room sync & live partner presence
│   ├── api/
│   │   ├── auth_utils.py      # Session auth & membership guards
│   │   ├── user_routes.py     # Register, login, profile, gated demo endpoints
│   │   ├── calendar_routes.py # Calendars, share codes, members, .ics export
│   │   └── event_routes.py    # Events & shared quick reminders endpoints
│   └── main/
│       └── routes.py          # App shell, invite redirects, /sw.js, /manifest.json
├── static/
│   ├── css/style.css          # Mobile-first & desktop responsive styles (light/dark)
│   ├── js/app.js              # SPA calendar engine, offline cache, swipe & PWA flows
│   ├── icons/                 # Standard, maskable, Apple touch (180px) & favicon PNGs
│   └── sw.js                  # Offline-capable PWA service worker
├── templates/
│   └── index.html             # Responsive PWA HTML shell
├── tests/
│   └── test_app.py            # Automated API, security, PWA & WebSocket test suite
├── app.py                     # Main entry point
├── config.py                  # Development, Production & Testing configurations
├── gunicorn.conf.py           # Production Gunicorn threaded worker config
├── Dockerfile / Procfile      # Container & PaaS deployment definitions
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

> **Important**: PWAs require **HTTPS** in production (except on `localhost`) for Service Workers, install prompts, and mobile notifications to activate. Terminate TLS at your cloud platform or reverse proxy (Caddy / Nginx / Cloudflare).

### Option A: Gunicorn (VPS / Render / Railway / Fly.io)

1. Copy `.env.example` to `.env` and configure production environment variables:
   ```ini
   FLASK_ENV=production
   SECRET_KEY=<64-char-random-hex>
   DATABASE_URL=postgresql://user:password@host:5432/calindar
   # Or persistent SQLite volume: DATABASE_URL=sqlite:///calindar.db
   SESSION_COOKIE_SECURE=true
   ENABLE_DEMO_MODE=false
   ```
2. Start with Gunicorn using `gunicorn.conf.py` (1 multi-threaded `gthread` worker preserves in-memory WebSocket rooms while handling concurrent connections):
   ```bash
   gunicorn -c gunicorn.conf.py app:app
   ```

### Option B: Docker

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

### Option C: Vercel (Serverless)

`vercel.json` and `api/index.py` are pre-configured for zero-step GitHub deployments on Vercel:
1. Import the repository on Vercel (deployed automatically via `vercel.json`).
2. For permanent data persistence across serverless cold starts, attach a PostgreSQL database (Vercel Postgres / Neon / Supabase) in your Vercel Project Settings — `POSTGRES_URL` or `DATABASE_URL` is detected automatically, and `SECRET_KEY` can be set in Environment Variables.

