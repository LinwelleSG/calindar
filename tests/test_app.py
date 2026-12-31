from datetime import timedelta
import unittest
from app import create_app, socketio
from app.models import db, utcnow_naive
from app.security import rate_limiter


class CalindarTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app('testing')
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        rate_limiter.clear()

        self.maya = self.app.test_client()
        self.alex = self.app.test_client()
        self.stranger = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def _register(self, client, username, password='secret123', display_name=None, color='#C86D51'):
        return client.post('/api/auth/register', json={
            'username': username,
            'password': password,
            'display_name': display_name or username.capitalize(),
            'avatar_color': color,
        })

    def test_pwa_manifest_icons_and_mobile_shell(self):
        home = self.maya.get('/')
        self.assertEqual(home.status_code, 200)
        html = home.get_data(as_text=True)
        self.assertIn('viewport-fit=cover', html)
        self.assertIn('apple-touch-icon.png', html)
        self.assertIn('mobileBottomNav', html)
        self.assertIn('data-vapid-key="', html)
        self.assertIn('/static/v/', html)

        import re
        hashed_js = re.search(r'(/static/v/[0-9a-f]{12}/js/app\.js)', html)
        hashed_css = re.search(r'(/static/v/[0-9a-f]{12}/css/style\.css)', html)
        self.assertIsNotNone(hashed_js, 'Expected SHA-256 versioned app.js URL in index.html')
        self.assertIsNotNone(hashed_css, 'Expected SHA-256 versioned style.css URL in index.html')

        with self.maya.get(hashed_js.group(1)) as vjs_res:
            self.assertEqual(vjs_res.status_code, 200)
            self.assertIn('javascript', vjs_res.headers['Content-Type'])
            self.assertIn('immutable', vjs_res.headers['Cache-Control'])

        with self.maya.get(hashed_css.group(1)) as vcss_res:
            self.assertEqual(vcss_res.status_code, 200)
            self.assertIn('text/css', vcss_res.headers['Content-Type'])

        with self.maya.get('/sw.js') as sw_res:
            self.assertEqual(sw_res.status_code, 200)
            self.assertIn('javascript', sw_res.headers['Content-Type'])
            self.assertIn('Service-Worker-Allowed', sw_res.headers)

        with self.maya.get('/static/js/app.js') as js_res:
            self.assertEqual(js_res.status_code, 200)
            self.assertIn('javascript', js_res.headers['Content-Type'])

        with self.maya.get('/static/css/style.css') as css_res:
            self.assertEqual(css_res.status_code, 200)
            self.assertIn('text/css', css_res.headers['Content-Type'])

        manifest_res = self.maya.get('/manifest.json')
        self.assertEqual(manifest_res.status_code, 200)
        self.assertIn('application/manifest+json', manifest_res.headers['Content-Type'])
        manifest = manifest_res.get_json()
        self.assertEqual(manifest['display'], 'standalone')
        self.assertEqual(manifest['orientation'], 'any')

        purposes = {icon['purpose'] for icon in manifest['icons']}
        self.assertIn('any', purposes)
        self.assertIn('maskable', purposes)
        self.assertGreaterEqual(len(manifest.get('shortcuts', [])), 2)

        # Verify every manifest icon, Apple touch icon, and /favicon.ico exists and is a valid PNG
        icon_urls = [icon['src'] for icon in manifest['icons']] + [
            '/static/icons/apple-touch-icon.png',
            '/favicon.ico',
        ]
        for url in icon_urls:
            with self.maya.get(url) as icon_res:
                self.assertEqual(icon_res.status_code, 200, f'Missing icon at {url}')
                self.assertTrue(icon_res.data.startswith(b'\x89PNG'), f'Invalid PNG at {url}')

        health_res = self.maya.get('/health')
        self.assertEqual(health_res.status_code, 200)
        self.assertEqual(health_res.get_json()['database'], 'connected')

        invite_res = self.maya.get('/join/abcd-2345')
        self.assertEqual(invite_res.status_code, 302)
        self.assertIn('/?join=ABCD2345', invite_res.headers['Location'])

    def test_authentication_and_security(self):
        me_resp = self.maya.get('/api/auth/me')
        self.assertEqual(me_resp.headers.get('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(me_resp.headers.get('X-Frame-Options'), 'SAMEORIGIN')
        self.assertEqual(me_resp.headers.get('Cache-Control'), 'no-store')
        self.assertFalse(me_resp.get_json()['authenticated'])

        self.assertEqual(self.maya.get('/api/calendars').status_code, 401)

        reg = self._register(self.maya, 'maya', 'love2026', 'Maya')
        self.assertEqual(reg.status_code, 201)
        self.assertEqual(reg.get_json()['user']['display_name'], 'Maya')

        # Cross-origin CSRF mutation attempt is rejected
        csrf_attempt = self.maya.post(
            '/api/calendars',
            json={'name': 'Evil Calendar'},
            headers={'Origin': 'https://attacker.example.com'},
        )
        self.assertEqual(csrf_attempt.status_code, 403)

        # Duplicate username rejected
        dup = self._register(self.alex, 'MAYA', 'otherpass')
        self.assertEqual(dup.status_code, 409)

        # Wrong password rejected
        self.maya.post('/api/auth/logout')
        bad_login = self.maya.post('/api/auth/login', json={'username': 'maya', 'password': 'wrong'})
        self.assertEqual(bad_login.status_code, 401)

        good_login = self.maya.post('/api/auth/login', json={'username': 'maya', 'password': 'love2026'})
        self.assertEqual(good_login.status_code, 200)
        self.assertEqual(good_login.get_json()['user']['username'], 'maya')

    def test_rate_limiting_and_demo_removed(self):
        # Exceeding 15 login attempts in 60s returns 429 Too Many Requests
        statuses = []
        for _ in range(16):
            r = self.stranger.post('/api/auth/login', json={'username': 'nobody', 'password': 'bad'})
            statuses.append(r.status_code)
        self.assertIn(429, statuses)

        # Verify demo endpoints and sign-in demo options are completely removed
        html = self.maya.get('/').get_data(as_text=True)
        self.assertNotIn('data-demo-persona', html)
        self.assertNotIn('Demo as Maya', html)
        self.assertEqual(self.maya.post('/api/auth/demo').status_code, 404)

    def test_partner_calendar_sharing_events_notes_and_ics(self):
        self._register(self.maya, 'maya', 'pass1234', 'Maya', '#C86D51')
        self._register(self.alex, 'alex', 'pass1234', 'Alex', '#4E7A65')
        self._register(self.stranger, 'outsider', 'pass1234', 'Outsider')

        cal_res = self.maya.post('/api/calendars', json={
            'name': 'Maya & Alex',
            'description': 'Our shared schedule',
            'emoji': '💑',
            'color': '#C86D51',
        })
        self.assertEqual(cal_res.status_code, 201)
        cal = cal_res.get_json()
        cal_id = cal['id']
        formatted_code = cal['formatted_share_code']
        self.assertEqual(len(cal['share_code']), 8)

        prev = self.alex.get(f'/api/calendars/preview/{formatted_code.lower()}')
        self.assertEqual(prev.status_code, 200)
        self.assertEqual(prev.get_json()['owner_name'], 'Maya')

        join_res = self.alex.post('/api/calendars/join', json={'share_code': formatted_code.lower()})
        self.assertEqual(join_res.status_code, 201)
        self.assertEqual(join_res.get_json()['calendar']['members_count'], 2)

        from datetime import timedelta
        from app.models import utcnow_naive

        future_base = utcnow_naive().replace(microsecond=0) + timedelta(days=3)
        future_anniv = future_base + timedelta(days=5)

        self.assertEqual(self.stranger.get(f'/api/calendars/{cal_id}/events').status_code, 403)
        self.assertEqual(self.stranger.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Intrusion',
            'start_time': future_base.strftime('%Y-%m-%dT18:00:00'),
            'end_time': future_base.strftime('%Y-%m-%dT19:00:00'),
        }).status_code, 403)

        ev1 = self.maya.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Our Anniversary',
            'category': 'celebration',
            'all_day': True,
            'start_time': future_anniv.strftime('%Y-%m-%dT00:00:00'),
            'end_time': future_anniv.strftime('%Y-%m-%dT23:59:59'),
            'recurrence': 'yearly',
            'reminder_minutes': 1440,
        })
        self.assertEqual(ev1.status_code, 201)

        ev2 = self.alex.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Dinner at Osteria',
            'location': 'Downtown',
            'category': 'together',
            'all_day': False,
            'start_time': future_base.strftime('%Y-%m-%dT19:30:00'),
            'end_time': future_base.strftime('%Y-%m-%dT21:30:00'),
            'reminder_minutes': 30,
        })
        self.assertEqual(ev2.status_code, 201)
        ev2_id = ev2.get_json()['id']
        self.assertEqual(ev2.get_json()['creator']['display_name'], 'Alex')
        self.assertIsNotNone(ev2.get_json()['created_by_id'])

        # Both partners see both events via /api/events and single-request /api/workspace
        maya_events = self.maya.get('/api/events').get_json()
        self.assertEqual(len(maya_events), 2)
        ws_bundle = self.alex.get('/api/workspace').get_json()
        self.assertEqual(len(ws_bundle['calendars']), 1)
        self.assertEqual(len(ws_bundle['events']), 2)

        upd = self.maya.put(f'/api/events/{ev2_id}', json={'title': 'Candlelight Dinner at Osteria'})
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.get_json()['title'], 'Candlelight Dinner at Osteria')

        note_res = self.maya.post(f'/api/calendars/{cal_id}/notes', json={
            'text': 'Pick up flowers & sparkling water',
            'due_at': future_base.strftime('%Y-%m-%dT17:00:00'),
        })
        self.assertEqual(note_res.status_code, 201)
        note_id = note_res.get_json()['id']

        check_res = self.alex.patch(f'/api/notes/{note_id}', json={'completed': True})
        self.assertEqual(check_res.status_code, 200)
        self.assertTrue(check_res.get_json()['completed'])
        self.assertEqual(check_res.get_json()['completed_by']['display_name'], 'Alex')

        ics_res = self.maya.get(f'/api/calendars/{cal_id}/export.ics')
        self.assertEqual(ics_res.status_code, 200)
        ics_text = ics_res.get_data(as_text=True)
        self.assertIn('BEGIN:VCALENDAR', ics_text)
        self.assertIn('RRULE:FREQ=YEARLY', ics_text)
        self.assertIn('BEGIN:VALARM', ics_text)
        self.assertIn('Candlelight Dinner at Osteria', ics_text)

        self.assertEqual(self.maya.delete(f'/api/calendars/{cal_id}/notes/completed').status_code, 200)
        self.assertEqual(len(self.alex.get('/api/notes').get_json()), 0)

        del_cal = self.maya.delete(f'/api/calendars/{cal_id}')
        self.assertEqual(del_cal.status_code, 200)
        self.assertEqual(len(self.alex.get('/api/calendars').get_json()), 0)

    def test_realtime_websocket_broadcast_between_partners(self):
        self._register(self.maya, 'maya', 'pass1234', 'Maya')
        self._register(self.alex, 'alex', 'pass1234', 'Alex')

        cal = self.maya.post('/api/calendars', json={'name': 'Live Sync Space'}).get_json()
        self.alex.post('/api/calendars/join', json={'share_code': cal['share_code']})

        maya_ws = socketio.test_client(self.app, flask_test_client=self.maya)
        alex_ws = socketio.test_client(self.app, flask_test_client=self.alex)
        self.assertTrue(maya_ws.is_connected())
        self.assertTrue(alex_ws.is_connected())

        maya_ws.get_received()
        alex_ws.get_received()

        from datetime import timedelta
        from app.models import utcnow_naive

        trip_start = utcnow_naive() + timedelta(days=2)
        trip_end = trip_start + timedelta(days=1, hours=9)

        self.maya.post('/api/events', json={
            'calendar_id': cal['id'],
            'title': 'Weekend Roadtrip',
            'start_time': trip_start.strftime('%Y-%m-%dT09:00:00'),
            'end_time': trip_end.strftime('%Y-%m-%dT18:00:00'),
        })

        alex_received = alex_ws.get_received()
        event_names = [pkt['name'] for pkt in alex_received]
        self.assertIn('event_created', event_names)

        maya_ws.disconnect()
        alex_ws.disconnect()

    def test_multi_container_vercel_blob_sqlite_sync(self):
        import os
        import tempfile
        from types import SimpleNamespace
        import app.blob_sync as bs_mod
        from sqlalchemy.pool import NullPool

        class FakeBlobStore:
            def __init__(self):
                self.files: dict[str, bytes] = {}

            def query_blobs(self, *, prefix=''):
                return [SimpleNamespace(pathname=k, size=len(v)) for k, v in sorted(self.files.items()) if k.startswith(prefix)]

            def get_blob(self, pathname, *, access='private'):
                return SimpleNamespace(body=self.files[pathname])

            def put_blob(self, pathname, body, **kwargs):
                self.files[pathname] = bytes(body)
                return SimpleNamespace(pathname=pathname)

            def delete_blob(self, url_or_pathname):
                keys = [url_or_pathname] if isinstance(url_or_pathname, str) else list(url_or_pathname)
                for k in keys:
                    self.files.pop(k, None)

        fake_blob = FakeBlobStore()
        tmpdir = tempfile.mkdtemp()
        try:
            db_a = os.path.join(tmpdir, 'container_a.db').replace('\\', '/')
            db_b = os.path.join(tmpdir, 'container_b.db').replace('\\', '/')

            def make_container_app(sqlite_file):
                from flask import Flask
                from config import BASE_DIR
                from app.models import db as models_db
                from app.api import api_bp as _
                c_app = Flask(
                    'app',
                    static_folder=os.path.join(BASE_DIR, 'static'),
                    template_folder=os.path.join(BASE_DIR, 'templates'),
                )
                c_app.config.update(
                    TESTING=True,
                    SECRET_KEY='shared-vercel-secret',
                    SQLALCHEMY_DATABASE_URI=f'sqlite:///{sqlite_file}',
                    SQLALCHEMY_TRACK_MODIFICATIONS=False,
                    SQLALCHEMY_ENGINE_OPTIONS={'poolclass': NullPool},
                    RATE_LIMIT_ENABLED=False,
                    FORCE_BLOB_SYNC_FOR_TEST=True,
                    BLOB_ADAPTER=fake_blob,
                )
                models_db.init_app(c_app)
                from app.api import api_bp
                from app.main import main_bp
                c_app.register_blueprint(api_bp, url_prefix='/api')
                c_app.register_blueprint(main_bp)
                bs_mod.register_blob_sync(c_app, models_db)
                with c_app.app_context():
                    models_db.create_all()
                return c_app

            bs_mod._loaded_blob_pathname = None
            app_a = make_container_app(db_a)
            client_a = app_a.test_client()

            # Register user on Container A
            reg = client_a.post('/api/auth/register', json={
                'username': 'lin',
                'password': 'password123',
                'display_name': 'Lin',
            })
            self.assertEqual(reg.status_code, 201)
            self.assertEqual(len(fake_blob.files), 1, 'Expected snapshot uploaded to Blob store')
            cookie_header = reg.headers.get('Set-Cookie')
            self.assertIsNotNone(cookie_header)
            cookie_name, cookie_val = cookie_header.split(';', 1)[0].split('=', 1)

            # Simulate cold Container B with its own isolated empty SQLite file!
            bs_mod._loaded_blob_pathname = None
            app_b = make_container_app(db_b)
            client_b = app_b.test_client()
            client_b.set_cookie(cookie_name, cookie_val)

            # Creating a calendar on Container B succeeds (no 401 Authentication required!)
            create_cal = client_b.post('/api/calendars', json={'name': 'test', 'emoji': '🌿'})
            self.assertEqual(create_cal.status_code, 201, create_cal.get_data(as_text=True))
            self.assertEqual(create_cal.get_json()['name'], 'test')

            # Container A now pulls the calendar created on Container B
            client_a.set_cookie(cookie_name, cookie_val)
            ws = client_a.get('/api/workspace')
            self.assertEqual(ws.status_code, 200)
            self.assertEqual(len(ws.get_json()['calendars']), 1)
            self.assertEqual(ws.get_json()['calendars'][0]['name'], 'test')
        finally:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_vercel_serverless_entrypoint(self):
        import api.index as vercel_entry
        vc = vercel_entry.app.test_client()
        self.assertEqual(vc.get('/').status_code, 200)
        self.assertEqual(vc.get('/manifest.json').status_code, 200)
        with vc.get('/sw.js') as sw_res:
            self.assertEqual(sw_res.status_code, 200)
        with vc.get('/static/js/app.js') as js_res:
            self.assertEqual(js_res.status_code, 200)
            self.assertIn('javascript', js_res.headers['Content-Type'])
        self.assertEqual(vc.get('/api/auth/me').status_code, 200)
        self.assertEqual(vc.get('/health').status_code, 200)

        from config import _sanitize_postgres_uri
        cleaned = _sanitize_postgres_uri(
            'postgres://u:p@pooler.supabase.com:6543/postgres?sslmode=require&supa=base-pooler.x&pgbouncer=true'
        )
        self.assertEqual(cleaned, 'postgresql://u:p@pooler.supabase.com:6543/postgres?sslmode=require')

        # Verify Vercel Queue consumer entrypoint imports cleanly without pydantic
        import api.queue_reminders as queue_entry
        self.assertIsNotNone(queue_entry.app)

    def test_web_push_subscription_timezone_and_exact_reminder_alerts(self):
        import json
        from datetime import datetime, timedelta
        from app.models import Event, SharedNote, utcnow_naive
        from app.push_service import (
            local_to_utc_naive,
            next_event_occurrence,
            process_queue_message,
            sweep_due_and_upcoming_reminders,
        )

        delivered_pushes = []

        def fake_webpush_sender(sub_info, encoded_data, priv_key, claim_email):
            delivered_pushes.append({
                'endpoint': sub_info['endpoint'],
                'payload': json.loads(encoded_data),
                'claim': claim_email,
            })

        self.app.config['WEBPUSH_SENDER'] = fake_webpush_sender

        self._register(self.maya, 'maya', 'pass1234', 'Maya')
        self._register(self.alex, 'alex', 'pass1234', 'Alex')

        vapid_res = self.maya.get('/api/push/vapid-public-key')
        self.assertEqual(vapid_res.status_code, 200)
        self.assertTrue(len(vapid_res.get_json()['public_key']) > 40)

        # Subscribe both Maya's phone and Alex's phone
        sub_maya = self.maya.post('/api/push/subscribe', json={
            'subscription': {
                'endpoint': 'https://fcm.googleapis.com/fcm/send/maya-phone-1',
                'keys': {'p256dh': 'maya_p256dh_key', 'auth': 'maya_auth_secret'},
            }
        })
        self.assertEqual(sub_maya.status_code, 201)
        self.assertEqual(sub_maya.get_json()['subscribed_devices'], 1)

        sub_alex = self.alex.post('/api/push/subscribe', json={
            'subscription': {
                'endpoint': 'https://web.push.apple.com/alex-iphone-1',
                'keys': {'p256dh': 'alex_p256dh_key', 'auth': 'alex_auth_secret'},
            }
        })
        self.assertEqual(sub_alex.status_code, 201)

        # Verify 1-tap Test Alert endpoint
        test_res = self.maya.post('/api/push/test')
        self.assertEqual(test_res.status_code, 200)
        self.assertEqual(len(delivered_pushes), 1)
        self.assertEqual(delivered_pushes[0]['endpoint'], 'https://fcm.googleapis.com/fcm/send/maya-phone-1')
        self.assertIn('Test Alert', delivered_pushes[0]['payload']['title'])
        delivered_pushes.clear()

        # Create shared calendar & join partner (joining immediately notifies Maya!)
        cal = self.maya.post('/api/calendars', json={'name': 'Maya & Alex'}).get_json()
        cal_id = cal['id']
        self.alex.post('/api/calendars/join', json={'share_code': cal['share_code']})
        self.assertEqual(len(delivered_pushes), 1)
        self.assertEqual(delivered_pushes[0]['payload']['kind'], 'partner_joined_calendar')
        self.assertEqual(delivered_pushes[0]['endpoint'], 'https://fcm.googleapis.com/fcm/send/maya-phone-1')
        delivered_pushes.clear()

        # Simulate user in UTC+8 (JS Date.getTimezoneOffset() == -480)
        tz_off = -480
        now_utc = utcnow_naive().replace(second=0, microsecond=0)
        now_local_utc8 = now_utc - timedelta(minutes=tz_off)  # UTC + 8 hours

        # 1. Event with "No reminder" (-1):
        #    Alex (the partner!) immediately receives an "added event" notification,
        #    while NO scheduled reminder trigger is created!
        no_rem_start = (now_local_utc8 + timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%S')
        no_rem_end = (now_local_utc8 + timedelta(minutes=65)).strftime('%Y-%m-%dT%H:%M:%S')
        ev_none_res = self.maya.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Quiet Reading',
            'start_time': no_rem_start,
            'end_time': no_rem_end,
            'reminder_minutes': -1,
            'tz_offset_minutes': tz_off,
        })
        self.assertEqual(ev_none_res.status_code, 201)
        ev_none_obj = db.session.get(Event, ev_none_res.get_json()['id'])
        self.assertIsNone(next_event_occurrence(ev_none_obj, now_utc=now_utc))
        self.assertEqual(len(delivered_pushes), 1)
        self.assertEqual(delivered_pushes[0]['endpoint'], 'https://web.push.apple.com/alex-iphone-1')
        self.assertEqual(delivered_pushes[0]['payload']['kind'], 'partner_event_created')
        self.assertIn('Maya added "Quiet Reading"', delivered_pushes[0]['payload']['title'])
        delivered_pushes.clear()

        # 2. Event starting in 30m locally (UTC+8) with 15m Reminder Alert:
        #    Alex immediately receives the partner "added event" notification;
        #    the timed 15m reminder is NOT due yet (exact UTC trigger = now_utc + 15m)
        future_start_local = now_local_utc8 + timedelta(minutes=30)
        future_end_local = future_start_local + timedelta(hours=1)
        ev_15_res = self.maya.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Anniversary Dinner',
            'location': 'Osteria',
            'start_time': future_start_local.strftime('%Y-%m-%dT%H:%M:%S'),
            'end_time': future_end_local.strftime('%Y-%m-%dT%H:%M:%S'),
            'reminder_minutes': 15,
            'tz_offset_minutes': tz_off,
        })
        self.assertEqual(ev_15_res.status_code, 201)
        ev_15_id = ev_15_res.get_json()['id']
        ev_15_obj = db.session.get(Event, ev_15_id)
        occ_local, occ_utc, trig_utc = next_event_occurrence(ev_15_obj, now_utc=now_utc)
        self.assertEqual(occ_utc, local_to_utc_naive(future_start_local, tz_off))
        self.assertEqual(trig_utc, now_utc + timedelta(minutes=15))
        # Only Alex's instant partner-event-added push fired so far (not the 15m reminder yet)
        self.assertEqual(len(delivered_pushes), 1)
        self.assertEqual(delivered_pushes[0]['endpoint'], 'https://web.push.apple.com/alex-iphone-1')
        self.assertEqual(delivered_pushes[0]['payload']['kind'], 'partner_event_created')
        self.assertIn('Maya added "Anniversary Dinner"', delivered_pushes[0]['payload']['title'])
        self.assertIn('📍 Osteria', delivered_pushes[0]['payload']['body'])
        delivered_pushes.clear()

        # User edits Reminder Alert from 15 minutes before -> 5 minutes before (notifies Alex of event update!):
        upd_res = self.maya.put(f'/api/events/{ev_15_id}', json={'reminder_minutes': 5})
        self.assertEqual(upd_res.status_code, 200)
        self.assertEqual(len(delivered_pushes), 1)
        self.assertEqual(delivered_pushes[0]['payload']['kind'], 'partner_event_updated')
        delivered_pushes.clear()

        # An older queued message for reminder_minutes=15 is safely ignored because reminder changed to 5
        stale_sent = process_queue_message({
            'kind': 'event',
            'event_id': ev_15_id,
            'occ_start': future_start_local.strftime('%Y-%m-%dT%H:%M:%S'),
            'reminder_minutes': 15,
        }, self.app)
        self.assertEqual(stale_sent, 0)
        self.assertEqual(len(delivered_pushes), 0)

        # When the 5-minute queue message fires, BOTH partners' phones receive the push!
        valid_msg = {
            'kind': 'event',
            'event_id': ev_15_id,
            'occ_start': future_start_local.strftime('%Y-%m-%dT%H:%M:%S'),
            'reminder_minutes': 5,
        }
        sent_count = process_queue_message(valid_msg, self.app)
        self.assertEqual(sent_count, 2)
        self.assertEqual(len(delivered_pushes), 2)
        recipients = {p['endpoint'] for p in delivered_pushes}
        self.assertIn('https://fcm.googleapis.com/fcm/send/maya-phone-1', recipients)
        self.assertIn('https://web.push.apple.com/alex-iphone-1', recipients)
        self.assertIn('Anniversary Dinner', delivered_pushes[0]['payload']['title'])

        # Duplicate redelivery of the exact same queue message is suppressed by ReminderDispatchLog
        dup_sent = process_queue_message(valid_msg, self.app)
        self.assertEqual(dup_sent, 0)
        self.assertEqual(len(delivered_pushes), 2)
        delivered_pushes.clear()

        # 3. Event with "At time of event" (reminder_minutes = 0) starting right now dispatches immediately!
        live_now_local = (utcnow_naive() - timedelta(minutes=tz_off)).replace(microsecond=0)
        now_start_str = (live_now_local + timedelta(seconds=1)).strftime('%Y-%m-%dT%H:%M:%S')
        now_end_str = (live_now_local + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%S')
        ev_zero_res = self.alex.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Call Each Other',
            'start_time': now_start_str,
            'end_time': now_end_str,
            'reminder_minutes': 0,
            'tz_offset_minutes': tz_off,
        })
        self.assertEqual(ev_zero_res.status_code, 201)
        # 1 partner-added push to Maya + 2 immediate "At time of event" pushes (Maya & Alex) = 3
        self.assertEqual(len(delivered_pushes), 3)
        self.assertEqual(delivered_pushes[0]['payload']['kind'], 'partner_event_created')
        self.assertIn('Alex added "Call Each Other"', delivered_pushes[0]['payload']['title'])
        self.assertIn('Call Each Other', delivered_pushes[1]['payload']['title'])
        delivered_pushes.clear()

        # 4. Timed Shared Reminder (SharedNote) in UTC+8 dispatches to both partners via sweep/queue
        due_now_str = (live_now_local + timedelta(seconds=1)).strftime('%Y-%m-%dT%H:%M:%S')
        note_res = self.maya.post(f'/api/calendars/{cal_id}/notes', json={
            'text': 'Pick up anniversary cake',
            'due_at': due_now_str,
            'tz_offset_minutes': tz_off,
        })
        self.assertEqual(note_res.status_code, 201)
        self.assertIsNotNone(db.session.get(SharedNote, note_res.get_json()['id']))
        # 2 immediate due-time reminder pushes + 1 partner_note_created push to Alex = 3
        self.assertEqual(len(delivered_pushes), 3)
        self.assertTrue(any('Pick up anniversary cake' in p['payload']['body'] for p in delivered_pushes))
        self.assertEqual(sweep_due_and_upcoming_reminders(self.app), 0)

        # Unsubscribe Maya's device
        unsub = self.maya.post('/api/push/unsubscribe', json={
            'endpoint': 'https://fcm.googleapis.com/fcm/send/maya-phone-1',
        })
        self.assertEqual(unsub.status_code, 200)
        self.assertEqual(self.maya.get('/api/push/status').get_json()['subscribed_devices'], 0)

    def test_future_only_chronology_and_edge_case_validations(self):
        from datetime import timedelta
        from app.models import utcnow_naive

        self._register(self.maya, 'maya', 'pass1234', 'Maya')
        self._register(self.alex, 'alex', 'pass1234', 'Alex')

        cal = self.maya.post('/api/calendars', json={'name': 'Future Space', 'emoji': '💼'}).get_json()
        self.assertEqual(cal['emoji'], '💼')
        cal_id = cal['id']
        self.alex.post('/api/calendars/join', json={'share_code': cal['share_code']})

        tz_off = -480  # UTC+8
        now_local = (utcnow_naive() - timedelta(minutes=tz_off)).replace(microsecond=0)

        # 1. Past timed event is rejected (400)
        past_timed = self.maya.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Past Meeting',
            'start_time': (now_local - timedelta(minutes=10)).strftime('%Y-%m-%dT%H:%M:%S'),
            'end_time': (now_local + timedelta(minutes=50)).strftime('%Y-%m-%dT%H:%M:%S'),
            'reminder_minutes': -1,
            'tz_offset_minutes': tz_off,
        })
        self.assertEqual(past_timed.status_code, 400)
        self.assertIn('future', past_timed.get_json()['error'].lower())

        # 2. Past all-day event (yesterday) is rejected (400), while today's all-day event succeeds (201)
        yesterday_all_day = self.maya.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Yesterday Trip',
            'all_day': True,
            'start_time': (now_local - timedelta(days=1)).strftime('%Y-%m-%dT00:00:00'),
            'end_time': (now_local - timedelta(days=1)).strftime('%Y-%m-%dT23:59:59'),
            'tz_offset_minutes': tz_off,
        })
        self.assertEqual(yesterday_all_day.status_code, 400)

        today_all_day = self.maya.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Today Milestone',
            'all_day': True,
            'start_time': now_local.strftime('%Y-%m-%dT00:00:00'),
            'end_time': now_local.strftime('%Y-%m-%dT23:59:59'),
            'reminder_minutes': 15,
            'tz_offset_minutes': tz_off,
        })
        self.assertEqual(today_all_day.status_code, 201)
        # Midnight today has already passed, so non-recurring today all-day auto-clamps reminder_minutes to -1
        self.assertEqual(today_all_day.get_json()['reminder_minutes'], -1)

        # 3. Zero-duration timed event (end_time == start_time) is rejected (400)
        same_ts = (now_local + timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%S')
        zero_dur = self.maya.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Zero Duration',
            'start_time': same_ts,
            'end_time': same_ts,
            'reminder_minutes': -1,
            'tz_offset_minutes': tz_off,
        })
        self.assertEqual(zero_dur.status_code, 400)

        # 4. Event starting in 10 minutes with a 1-day-before reminder (already passed!) is rejected (400)
        impossible_rem = self.maya.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Soon Coffee',
            'start_time': (now_local + timedelta(minutes=10)).strftime('%Y-%m-%dT%H:%M:%S'),
            'end_time': (now_local + timedelta(minutes=70)).strftime('%Y-%m-%dT%H:%M:%S'),
            'reminder_minutes': 1440,
            'tz_offset_minutes': tz_off,
        })
        self.assertEqual(impossible_rem.status_code, 400)
        self.assertIn('reminder', impossible_rem.get_json()['error'].lower())

        # 5. Recurring event with recurrence_until BEFORE start_time is rejected (400)
        bad_until = self.maya.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Weekly Gym',
            'start_time': (now_local + timedelta(days=5)).strftime('%Y-%m-%dT09:00:00'),
            'end_time': (now_local + timedelta(days=5)).strftime('%Y-%m-%dT10:00:00'),
            'recurrence': 'weekly',
            'recurrence_until': (now_local + timedelta(days=2)).strftime('%Y-%m-%dT23:59:59'),
            'reminder_minutes': 15,
            'tz_offset_minutes': tz_off,
        })
        self.assertEqual(bad_until.status_code, 400)

        # 6. Rescheduling an existing future event's start_time into the past is rejected (400)
        valid_ev = self.maya.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Future Dinner',
            'start_time': (now_local + timedelta(hours=4)).strftime('%Y-%m-%dT%H:%M:%S'),
            'end_time': (now_local + timedelta(hours=6)).strftime('%Y-%m-%dT%H:%M:%S'),
            'reminder_minutes': 15,
            'tz_offset_minutes': tz_off,
        })
        self.assertEqual(valid_ev.status_code, 201)
        valid_ev_id = valid_ev.get_json()['id']

        move_to_past = self.maya.put(f'/api/events/{valid_ev_id}', json={
            'start_time': (now_local - timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%S'),
            'end_time': (now_local - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%S'),
            'tz_offset_minutes': tz_off,
        })
        self.assertEqual(move_to_past.status_code, 400)

        # 7. SharedNote with past due_at is rejected (400)
        past_note = self.maya.post(f'/api/calendars/{cal_id}/notes', json={
            'text': 'Late task',
            'due_at': (now_local - timedelta(minutes=15)).strftime('%Y-%m-%dT%H:%M:%S'),
            'tz_offset_minutes': tz_off,
        })
        self.assertEqual(past_note.status_code, 400)

        # 8. transfer-ownership rejects invalid/self IDs cleanly with 400 (never 500)
        self.assertEqual(
            self.maya.post(f'/api/calendars/{cal_id}/transfer-ownership', json={'new_owner_id': 'not-an-int'}).status_code,
            400,
        )
        maya_id = self.maya.get('/api/auth/me').get_json()['user']['id']
        self.assertEqual(
            self.maya.post(f'/api/calendars/{cal_id}/transfer-ownership', json={'new_owner_id': maya_id}).status_code,
            400,
        )

        # 9. Signing out of one device unsubscribes ONLY that device's push endpoint
        self.maya.post('/api/push/subscribe', json={
            'subscription': {
                'endpoint': 'https://fcm.googleapis.com/fcm/send/maya-shared-laptop',
                'keys': {'p256dh': 'k1', 'auth': 'a1'},
            }
        })
        self.maya.post('/api/push/subscribe', json={
            'subscription': {
                'endpoint': 'https://fcm.googleapis.com/fcm/send/maya-personal-phone',
                'keys': {'p256dh': 'k2', 'auth': 'a2'},
            }
        })
        self.assertEqual(self.maya.get('/api/push/status').get_json()['subscribed_devices'], 2)

        out = self.maya.post('/api/auth/logout', json={
            'endpoint': 'https://fcm.googleapis.com/fcm/send/maya-shared-laptop',
        })
        self.assertEqual(out.status_code, 200)
        self.assertTrue(out.get_json()['unsubscribed_device'])

        self.maya.post('/api/auth/login', json={'username': 'maya', 'password': 'pass1234'})
        status_after = self.maya.get('/api/push/status').get_json()
        self.assertEqual(status_after['subscribed_devices'], 1)
        self.assertTrue(status_after['devices'][0]['endpoint_tail'].endswith('personal-phone'))

    def test_ai_schedule_image_and_pdf_import_pipeline(self):
        """Verify image & PDF storage, AI name extraction dropdown, off-duty filtering, overnight shifts, and future-only import."""
        import io
        from PIL import Image

        self._register(self.maya, 'maya', 'pass1234', 'Maya Lin')
        self._register(self.alex, 'alex', 'pass1234', 'Alex Rivera')

        create_cal = self.maya.post('/api/calendars', json={
            'name': 'Maya & Alex Duty Sync',
            'emoji': '💼',
            'color': '#3D7A99',
        })
        self.assertEqual(create_cal.status_code, 201)
        cal_data = create_cal.get_json()
        cal_id = cal_data['id']
        self.alex.post('/api/calendars/join', json={'share_code': cal_data['share_code']})

        tz_off = -480  # UTC+8
        now_local = utcnow_naive() - timedelta(minutes=tz_off)
        d_past_2 = (now_local - timedelta(days=2)).date().isoformat()
        d_past_1 = (now_local - timedelta(days=1)).date().isoformat()
        d_fut_1 = (now_local + timedelta(days=1)).date().isoformat()
        d_fut_2 = (now_local + timedelta(days=2)).date().isoformat()
        d_fut_3 = (now_local + timedelta(days=3)).date().isoformat()
        d_fut_4 = (now_local + timedelta(days=4)).date().isoformat()
        d_fut_5 = (now_local + timedelta(days=5)).date().isoformat()
        d_fut_6 = (now_local + timedelta(days=6)).date().isoformat()

        # Build a valid synthetic schedule PNG image
        img_buf = io.BytesIO()
        Image.new('RGB', (640, 420), color=(250, 247, 242)).save(img_buf, format='PNG')
        png_bytes = img_buf.getvalue()

        # 1. Spoofed non-image / non-PDF bytes are rejected cleanly with 400
        bad_upload = self.maya.post(
            '/api/imports/upload',
            data={
                'file': (io.BytesIO(b'not-a-real-image-or-pdf'), 'fake.jpg'),
                'calendar_id': str(cal_id),
            },
            content_type='multipart/form-data',
        )
        self.assertEqual(bad_upload.status_code, 400)

        # 2. Verify zero API-key UI exists in customer-facing HTML and public /api/imports/ai-config is removed
        home_html = self.maya.get('/').get_data(as_text=True)
        self.assertNotIn('importAiKeyBox', home_html)
        self.assertNotIn('importGeminiKeyInput', home_html)
        self.assertNotIn('Connect Gemini Key', home_html)
        self.assertEqual(self.maya.post('/api/imports/ai-config', json={'api_key': 'anything'}).status_code, 404)
        self.assertNotIn('key_hint', self.maya.get('/api/imports/ai-status').get_json())

        # 3. Install deterministic hospital nursing roster AI adapter (counting AI calls to verify SHA-256 caching!)
        overview_call_counter = {'calls': 0}

        class FakeHospitalRosterAdapter:
            def analyze_overview(self, *, file_bytes, mime_type, reference_date):
                overview_call_counter['calls'] += 1
                return {
                    'is_schedule_document': True,
                    'has_explicit_legend': True,
                    'schedule_format': 'roster_matrix',
                    'document_title': 'Nursing Staff Schedule (Dialmed)',
                    'organization_unit': 'Artificial Kidney Unit (Dialysis Unit) — James L. Gordon Memorial Hospital',
                    'period_label': 'December 16–31, 2026',
                    'columns': [
                        {'col_index': 1, 'header': 'P2', 'iso_date': d_past_2},
                        {'col_index': 2, 'header': 'P1', 'iso_date': d_past_1},
                        {'col_index': 3, 'header': 'F1', 'iso_date': d_fut_1},
                        {'col_index': 4, 'header': 'F2', 'iso_date': d_fut_2},
                        {'col_index': 5, 'header': 'F3', 'iso_date': d_fut_3},
                        {'col_index': 6, 'header': 'F4', 'iso_date': d_fut_4},
                        {'col_index': 7, 'header': 'F5', 'iso_date': d_fut_5},
                    ],
                    'legend': [
                        {'code': 'X', 'label': 'OFF DUTY', 'is_work_shift': False, 'all_day': True, 'start_time_24h': '', 'end_time_24h': '', 'ends_next_day': False},
                        {'code': 'E', 'label': 'Early Morning Shift', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '07:00', 'end_time_24h': '15:00', 'ends_next_day': False},
                        {'code': 'L', 'label': 'Late Afternoon Shift', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '15:00', 'end_time_24h': '23:00', 'ends_next_day': False},
                        {'code': 'N', 'label': 'Night Shift', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '23:00', 'end_time_24h': '07:00', 'ends_next_day': True},
                        {'code': 'AM', 'label': 'Morning Shift (7:00AM-7:OOPM)', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '7:00AM', 'end_time_24h': '7:OOPM', 'ends_next_day': False},
                        {'code': 'SL', 'label': 'Sick Leave', 'is_work_shift': True, 'all_day': True, 'start_time_24h': '', 'end_time_24h': '', 'ends_next_day': False},
                        {'code': 'SLP', 'label': 'Speacial Leave Privilege', 'is_work_shift': True, 'all_day': True, 'start_time_24h': '', 'end_time_24h': '', 'ends_next_day': False},
                    ],
                    'people': [
                        {'name': 'NURSES', 'group': '', 'row_order': 0},
                        {'name': 'Perez, Britney', 'group': 'NURSES', 'row_order': 1},
                        {'name': 'Pagaduan, Cyreign', 'group': 'NURSES', 'row_order': 2},
                        {'name': 'Hershey Fiona Rosales', 'group': 'NURSES', 'row_order': 3},
                        {'name': 'Serafin, Mark Duniel', 'group': 'TECHNICIAN', 'row_order': 4},
                        {'name': 'E duty', 'group': '', 'row_order': 5},
                        {'name': 'L duty', 'group': '', 'row_order': 6},
                        {'name': 'N duty', 'group': '', 'row_order': 7},
                        {'name': 'Total', 'group': '', 'row_order': 8},
                        {'name': 'Approved by: Noreen Alcasid Espedido, RN', 'group': '', 'row_order': 9},
                    ],
                }

            def extract_person(self, *, file_bytes, mime_type, person_name, analysis):
                return {
                    'person_name': person_name,
                    'row_total_printed': '80',
                    'verification_note': 'Verified active shifts and off-duty codes',
                    'entries': [
                        {'iso_date': d_past_2, 'column_header': 'P2', 'code': 'E', 'label': 'Early Morning Shift', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '07:00', 'end_time_24h': '15:00', 'ends_next_day': False, 'notes': ''},
                        {'iso_date': d_past_1, 'column_header': 'P1', 'code': 'N', 'label': 'Night Shift', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '23:00', 'end_time_24h': '07:00', 'ends_next_day': True, 'notes': ''},
                        {'iso_date': d_fut_1, 'column_header': 'F1', 'code': 'X', 'label': 'OFF DUTY', 'is_work_shift': False, 'all_day': True, 'start_time_24h': '', 'end_time_24h': '', 'ends_next_day': False, 'notes': ''},
                        {'iso_date': d_fut_2, 'column_header': 'F2', 'code': 'SL', 'label': 'Sick Leave', 'is_work_shift': True, 'all_day': True, 'start_time_24h': '', 'end_time_24h': '', 'ends_next_day': False, 'notes': ''},
                        {'iso_date': d_fut_3, 'column_header': 'F3', 'code': 'E', 'label': 'Early Morning Shift', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '07:00', 'end_time_24h': '15:00', 'ends_next_day': False, 'notes': ''},
                        {'iso_date': d_fut_4, 'column_header': 'F4', 'code': 'L', 'label': 'Late Afternoon Shift', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '15:00', 'end_time_24h': '23:00', 'ends_next_day': False, 'notes': 'Handwritten update'},
                        {'iso_date': d_fut_5, 'column_header': 'F5', 'code': 'N', 'label': 'Night Shift', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '23:00', 'end_time_24h': '07:00', 'ends_next_day': True, 'notes': ''},
                    ],
                }

        self.app.config['AI_ANALYZER_ADAPTER'] = FakeHospitalRosterAdapter()

        # 4. Upload PNG schedule image -> analyzed immediately using server-managed AI adapter
        first_upload = self.maya.post(
            '/api/imports/upload',
            data={
                'file': (io.BytesIO(png_bytes), 'dialysis_roster_dec.png'),
                'calendar_id': str(cal_id),
                'tz_offset_minutes': str(tz_off),
            },
            content_type='multipart/form-data',
        )
        self.assertEqual(first_upload.status_code, 201)
        first_json = first_upload.get_json()
        self.assertFalse(first_json['cached'])
        self.assertEqual(overview_call_counter['calls'], 1)
        doc_info = first_json['document']
        img_doc_id = doc_info['id']

        # Stored image bytes stream back cleanly via /api/imports/<id>/file
        streamed_img = self.maya.get(f'/api/imports/{img_doc_id}/file')
        self.assertEqual(streamed_img.status_code, 200)
        self.assertIn('image/', streamed_img.content_type)
        self.assertGreater(len(streamed_img.data), 100)

        # Uploading the exact same image again hits SHA-256 cache (0 extra AI calls!)
        dup_img_upload = self.alex.post(
            '/api/imports/upload',
            data={
                'file': (io.BytesIO(png_bytes), 'copy_of_roster.png'),
                'calendar_id': str(cal_id),
                'tz_offset_minutes': str(tz_off),
            },
            content_type='multipart/form-data',
        )
        self.assertEqual(dup_img_upload.status_code, 201)
        self.assertTrue(dup_img_upload.get_json()['cached'])
        self.assertEqual(overview_call_counter['calls'], 1)
        self.alex.delete(f'/api/imports/{dup_img_upload.get_json()["document"]["id"]}')

        # Non-person summary/header/signatory rows MUST be filtered out automatically!
        extracted_names = [p['name'] for p in doc_info['people']]
        self.assertEqual(
            extracted_names,
            [
                'Perez, Britney',
                'Pagaduan, Cyreign',
                'Hershey Fiona Rosales',
                'Serafin, Mark Duniel',
            ],
        )

        # Printed OCR typo "7:OOPM" fixed to "19:00", and SL / SLP forced to is_work_shift=False
        legend_map = {item['code']: item for item in doc_info['legend']}
        self.assertEqual(legend_map['AM']['end_time_24h'], '19:00')
        self.assertFalse(legend_map['SL']['is_work_shift'])
        self.assertFalse(legend_map['SLP']['is_work_shift'])
        self.assertTrue(legend_map['N']['ends_next_day'])

        # 5. Also verify PDF upload, storage, and partner access vs outsider isolation
        pdf_bytes = b'%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n'
        pdf_upload = self.maya.post(
            '/api/imports/upload',
            data={
                'file': (io.BytesIO(pdf_bytes), 'december_nursing_roster.pdf'),
                'calendar_id': str(cal_id),
                'tz_offset_minutes': str(tz_off),
            },
            content_type='multipart/form-data',
        )
        self.assertEqual(pdf_upload.status_code, 201)
        pdf_doc = pdf_upload.get_json()['document']
        self.assertTrue(pdf_doc['is_pdf'])
        pdf_doc_id = pdf_doc['id']

        # Partner Alex (in cal_id) can stream the stored PDF and list stored schedules
        alex_pdf = self.alex.get(f'/api/imports/{pdf_doc_id}/file')
        self.assertEqual(alex_pdf.status_code, 200)
        self.assertEqual(alex_pdf.content_type, 'application/pdf')
        self.assertEqual(len(self.alex.get('/api/imports').get_json()['documents']), 2)

        # Outsider user cannot access stored schedule documents or stream files (403)
        outsider = self.app.test_client()
        self._register(outsider, 'outsider', 'pass1234', 'Outsider')
        self.assertEqual(outsider.get(f'/api/imports/{pdf_doc_id}').status_code, 403)
        self.assertEqual(outsider.get(f'/api/imports/{pdf_doc_id}/file').status_code, 403)

        # 6. Extract Perez, Britney's schedule from the dropdown
        ext_res = self.maya.post(
            f'/api/imports/{pdf_doc_id}/extract-schedule',
            json={'person_name': 'Perez, Britney', 'tz_offset_minutes': tz_off},
        )
        self.assertEqual(ext_res.status_code, 200)
        ext_data = ext_res.get_json()
        self.assertEqual(ext_data['summary']['total_entries'], 7)
        self.assertEqual(ext_data['summary']['upcoming_importable_count'], 3)
        self.assertEqual(ext_data['summary']['past_skipped_count'], 2)
        self.assertEqual(ext_data['summary']['off_duty_skipped_count'], 2)

        # 7. Commit schedule (passing ALL 7 keys to prove server strictly skips past & off-duty items!)
        all_keys = [e['entry_key'] for e in ext_data['entries']]
        commit_res = self.maya.post(
            f'/api/imports/{pdf_doc_id}/commit',
            json={
                'calendar_id': cal_id,
                'person_name': 'Perez, Britney',
                'include_name_in_title': True,
                'reminder_minutes': 30,
                'tz_offset_minutes': tz_off,
                'selected_entry_keys': all_keys,
            },
        )
        self.assertEqual(commit_res.status_code, 201)
        commit_json = commit_res.get_json()
        self.assertEqual(commit_json['created_count'], 3)
        self.assertEqual(commit_json['skipped_past'], 2)
        self.assertEqual(commit_json['skipped_off_duty'], 2)

        cal_events = self.maya.get(f'/api/calendars/{cal_id}/events').get_json()
        self.assertEqual(len(cal_events), 3)
        self.assertEqual(cal_events[0]['title'], 'Britney · Early Morning Shift (E)')
        self.assertEqual(cal_events[0]['start_time'], f'{d_fut_3}T07:00:00')
        self.assertEqual(cal_events[0]['end_time'], f'{d_fut_3}T15:00:00')
        self.assertEqual(
            cal_events[0]['location'],
            'Artificial Kidney Unit (Dialysis Unit) — James L. Gordon Memorial Hospital',
        )

        # Overnight Night Shift (N: 11:00 PM -> 7:00 AM next day) rolled cleanly to d_fut_6!
        self.assertEqual(cal_events[2]['title'], 'Britney · Night Shift (N)')
        self.assertEqual(cal_events[2]['start_time'], f'{d_fut_5}T23:00:00')
        self.assertEqual(cal_events[2]['end_time'], f'{d_fut_6}T07:00:00')

        # 8. Re-importing the exact same person's schedule prevents duplicate events (409)
        dup_commit = self.maya.post(
            f'/api/imports/{pdf_doc_id}/commit',
            json={
                'calendar_id': cal_id,
                'person_name': 'Perez, Britney',
                'include_name_in_title': True,
                'reminder_minutes': 30,
                'tz_offset_minutes': tz_off,
                'selected_entry_keys': all_keys,
            },
        )
        self.assertEqual(dup_commit.status_code, 409)
        self.assertEqual(len(self.maya.get(f'/api/calendars/{cal_id}/events').get_json()), 3)

        # 9. Deleting stored PDF removes the stored file while preserving imported calendar shifts
        del_res = self.maya.delete(f'/api/imports/{pdf_doc_id}')
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(self.maya.get(f'/api/imports/{pdf_doc_id}/file').status_code, 404)
        self.assertEqual(len(self.maya.get(f'/api/calendars/{cal_id}/events').get_json()), 3)

    def test_rapid_double_submit_idempotency_guards(self):
        """Verify rapid double-clicks on Create Calendar, Add Event, and Add Reminder never create duplicates."""
        self._register(self.maya, 'maya', 'pass1234', 'Maya Lin')

        # 1. Rapid double-submit on Create Calendar
        c1 = self.maya.post('/api/calendars', json={'name': 'Double Tap Cal', 'emoji': '💑'})
        c2 = self.maya.post('/api/calendars', json={'name': 'Double Tap Cal', 'emoji': '💑'})
        self.assertEqual(c1.status_code, 201)
        self.assertEqual(c2.status_code, 200)
        self.assertTrue(c2.get_json().get('deduplicated'))
        self.assertEqual(c1.get_json()['id'], c2.get_json()['id'])
        self.assertEqual(len(self.maya.get('/api/calendars').get_json()), 1)
        cal_id = c1.get_json()['id']

        # 2. Rapid double-submit on Add Event
        start_iso = (utcnow_naive() + timedelta(days=2)).strftime('%Y-%m-%dT14:00:00')
        end_iso = (utcnow_naive() + timedelta(days=2)).strftime('%Y-%m-%dT15:30:00')
        ev_payload = {
            'calendar_id': cal_id,
            'title': 'Date Night Dinner',
            'start_time': start_iso,
            'end_time': end_iso,
            'reminder_minutes': 15,
            'tz_offset_minutes': 0,
        }
        e1 = self.maya.post('/api/events', json=ev_payload)
        e2 = self.maya.post('/api/events', json=ev_payload)
        self.assertEqual(e1.status_code, 201)
        self.assertEqual(e2.status_code, 200)
        self.assertTrue(e2.get_json().get('deduplicated'))
        self.assertEqual(e1.get_json()['id'], e2.get_json()['id'])
        self.assertEqual(len(self.maya.get(f'/api/calendars/{cal_id}/events').get_json()), 1)

        # 3. Rapid double-submit on Add Shared Reminder
        n1 = self.maya.post(f'/api/calendars/{cal_id}/notes', json={'text': 'Pick up flowers'})
        n2 = self.maya.post(f'/api/calendars/{cal_id}/notes', json={'text': 'Pick up flowers'})
        self.assertEqual(n1.status_code, 201)
        self.assertEqual(n2.status_code, 200)
        self.assertTrue(n2.get_json().get('deduplicated'))
        self.assertEqual(n1.get_json()['id'], n2.get_json()['id'])
        self.assertEqual(len(self.maya.get('/api/notes').get_json()), 1)

    def test_no_legend_schedule_legend_time_editing_and_per_shift_overrides(self):
        """Verify schedules without a printed legend allow editing AI-estimated shift legend times and individual day times."""
        import io
        from PIL import Image

        self._register(self.maya, 'maya', 'pass1234', 'Maya Lin')
        cal_res = self.maya.post('/api/calendars', json={'name': 'Prod Support Space', 'emoji': '💼'})
        cal_id = cal_res.get_json()['id']

        tz_off = -480
        now_local = utcnow_naive() - timedelta(minutes=tz_off)
        d1 = (now_local + timedelta(days=2)).date().isoformat()
        d2 = (now_local + timedelta(days=3)).date().isoformat()
        d3 = (now_local + timedelta(days=4)).date().isoformat()
        d4 = (now_local + timedelta(days=5)).date().isoformat()

        class FakeNoLegendSupportAdapter:
            def analyze_overview(self, *, file_bytes, mime_type, reference_date):
                return {
                    'is_schedule_document': True,
                    'has_explicit_legend': False,
                    'schedule_format': 'roster_matrix',
                    'document_title': 'Production Support Schedule',
                    'organization_unit': '',
                    'period_label': 'December – January',
                    'columns': [
                        {'col_index': 1, 'header': '29', 'iso_date': d1},
                        {'col_index': 2, 'header': '30', 'iso_date': d2},
                        {'col_index': 3, 'header': '31', 'iso_date': d3},
                        {'col_index': 4, 'header': '1', 'iso_date': d4},
                    ],
                    'legend': [
                        {'code': 'AM', 'label': 'Morning Shift', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '06:00', 'end_time_24h': '14:00', 'ends_next_day': False},
                        {'code': 'PM', 'label': 'Afternoon Shift', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '14:00', 'end_time_24h': '22:00', 'ends_next_day': False},
                        {'code': 'GY', 'label': 'Graveyard Shift', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '22:00', 'end_time_24h': '06:00', 'ends_next_day': True},
                        {'code': 'VL', 'label': 'Vacation Leave', 'is_work_shift': False, 'all_day': True, 'start_time_24h': '', 'end_time_24h': '', 'ends_next_day': False},
                    ],
                    'people': [
                        {'name': 'Marwin Bello', 'group': '', 'row_order': 1},
                        {'name': 'Wendell Segundo', 'group': '', 'row_order': 2},
                    ],
                }

            def extract_person(self, *, file_bytes, mime_type, person_name, analysis):
                return {
                    'person_name': person_name,
                    'row_total_printed': '',
                    'verification_note': '',
                    'entries': [
                        {'iso_date': d1, 'column_header': '29', 'code': 'AM', 'label': 'Morning Shift', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '06:00', 'end_time_24h': '14:00', 'ends_next_day': False, 'notes': ''},
                        {'iso_date': d2, 'column_header': '30', 'code': 'PM', 'label': 'Afternoon Shift', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '14:00', 'end_time_24h': '22:00', 'ends_next_day': False, 'notes': ''},
                        {'iso_date': d3, 'column_header': '31', 'code': 'GY', 'label': 'Graveyard Shift', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '22:00', 'end_time_24h': '06:00', 'ends_next_day': True, 'notes': ''},
                        {'iso_date': d4, 'column_header': '1', 'code': 'VL', 'label': 'Vacation Leave', 'is_work_shift': False, 'all_day': True, 'start_time_24h': '', 'end_time_24h': '', 'ends_next_day': False, 'notes': ''},
                    ],
                }

        self.app.config['AI_ANALYZER_ADAPTER'] = FakeNoLegendSupportAdapter()

        img_buf = io.BytesIO()
        Image.new('RGB', (480, 260), color=(240, 240, 240)).save(img_buf, format='PNG')
        up_res = self.maya.post(
            '/api/imports/upload',
            data={'file': (io.BytesIO(img_buf.getvalue()), 'prod_support.png'), 'calendar_id': str(cal_id)},
            content_type='multipart/form-data',
        )
        self.assertEqual(up_res.status_code, 201)
        doc = up_res.get_json()['document']
        doc_id = doc['id']
        self.assertFalse(doc['has_explicit_legend'])

        # Extract Wendell Segundo initially (uses AI-guessed 06:00-14:00, 14:00-22:00, 22:00-06:00)
        ext1 = self.maya.post(
            f'/api/imports/{doc_id}/extract-schedule',
            json={'person_name': 'Wendell Segundo', 'tz_offset_minutes': tz_off},
        )
        self.assertEqual(ext1.status_code, 200)

        # Identical start & end time in legend edit is rejected with 400
        bad_patch = self.maya.patch(
            f'/api/imports/{doc_id}/legend',
            json={'legend': [{'code': 'AM', 'start_time_24h': '08:00', 'end_time_24h': '08:00'}]},
        )
        self.assertEqual(bad_patch.status_code, 400)

        # User edits the AI-estimated legend hours to match their real workplace shifts
        patch_res = self.maya.patch(
            f'/api/imports/{doc_id}/legend',
            json={
                'legend': [
                    {'code': 'AM', 'start_time_24h': '08:00', 'end_time_24h': '17:00'},
                    {'code': 'PM', 'start_time_24h': '15:00', 'end_time_24h': '23:00'},
                    {'code': 'GY', 'start_time_24h': '23:00', 'end_time_24h': '08:00'},
                ],
                'person_name': 'Wendell Segundo',
                'tz_offset_minutes': tz_off,
            },
        )
        self.assertEqual(patch_res.status_code, 200)
        patched_entries = patch_res.get_json()['person_schedule']['entries']
        self.assertEqual(patched_entries[0]['start_time'], f'{d1}T08:00:00')
        self.assertEqual(patched_entries[0]['end_time'], f'{d1}T17:00:00')
        self.assertEqual(patched_entries[1]['start_time'], f'{d2}T15:00:00')
        self.assertEqual(patched_entries[1]['end_time'], f'{d2}T23:00:00')
        self.assertEqual(patched_entries[2]['start_time'], f'{d3}T23:00:00')
        self.assertEqual(patched_entries[2]['end_time'], f'{d4}T08:00:00')
        self.assertTrue(patched_entries[2]['ends_next_day'])

        # User ALSO customizes one individual day's shift hours (d2 PM -> 13:30 to 21:30) right before commit
        pm_key = patched_entries[1]['entry_key']
        commit_res = self.maya.post(
            f'/api/imports/{doc_id}/commit',
            json={
                'calendar_id': cal_id,
                'person_name': 'Wendell Segundo',
                'include_name_in_title': True,
                'reminder_minutes': 30,
                'tz_offset_minutes': tz_off,
                'selected_entry_keys': [e['entry_key'] for e in patched_entries if e['importable']],
                'entry_time_overrides': {
                    pm_key: {'start_time_24h': '13:30', 'end_time_24h': '21:30'},
                },
            },
        )
        self.assertEqual(commit_res.status_code, 201)
        events = self.maya.get(f'/api/calendars/{cal_id}/events').get_json()
        self.assertEqual(len(events), 3)
        self.assertEqual(events[0]['start_time'], f'{d1}T08:00:00')
        self.assertEqual(events[0]['end_time'], f'{d1}T17:00:00')
        self.assertEqual(events[1]['start_time'], f'{d2}T13:30:00')
        self.assertEqual(events[1]['end_time'], f'{d2}T21:30:00')
        self.assertEqual(events[2]['start_time'], f'{d3}T23:00:00')
        self.assertEqual(events[2]['end_time'], f'{d4}T08:00:00')

    def test_2d_matrix_checksum_self_healing_and_legacy_doc_upgrade(self):
        """Verify legacy stored schedules auto-upgrade to table_bbox + 2D matrix and self-heal row/column checksum mismatches."""
        import io
        from unittest.mock import patch
        from PIL import Image
        from app.models import ScheduleDocument
        from app.schedule_import_service import _check_codes_match_printed_total

        legend_by_code = {
            'E': {'code': 'E', 'label': 'EARLY MORNING', 'is_work_shift': True, 'start_time_24h': '07:00', 'end_time_24h': '15:00', 'ends_next_day': False},
            'L': {'code': 'L', 'label': 'LATE AFTERNOON', 'is_work_shift': True, 'start_time_24h': '15:00', 'end_time_24h': '23:00', 'ends_next_day': False},
            'X': {'code': 'X', 'label': 'OFF DUTY', 'is_work_shift': False, 'start_time_24h': '', 'end_time_24h': '', 'ends_next_day': False},
        }
        exact_10 = ['X', 'E', 'E', 'L', 'L', 'X', 'E', 'E', 'E', 'E', 'X', 'X', 'L', 'L', 'X']
        drifted_11 = ['X', 'E', 'E', 'L', 'L', 'X', 'E', 'E', 'E', 'E', 'X', 'L', 'X', 'E', 'L']
        self.assertEqual(_check_codes_match_printed_total(exact_10, '80', legend_by_code)[0], True)
        ok_drift, reason_drift = _check_codes_match_printed_total(drifted_11, '80', legend_by_code)
        self.assertFalse(ok_drift)
        self.assertIn('88 hours', reason_drift)

        self._register(self.maya, 'maya', 'pass1234', 'Maya Lin')
        cal_id = self.maya.post('/api/calendars', json={'name': 'Ward Schedule', 'emoji': '🏥'}).get_json()['id']

        tz_off = -480
        base_d = (utcnow_naive() - timedelta(minutes=tz_off) + timedelta(days=5)).date()
        cols = [
            {'col_index': i + 1, 'header': str(i + 1), 'iso_date': (base_d + timedelta(days=i)).isoformat()}
            for i in range(4)
        ]
        legend_list = list(legend_by_code.values())
        people_list = [
            {'name': 'Dela Cruz, Gilbette Marie', 'group': 'NURSES', 'row_order': 1},
            {'name': 'Ticar, Erielle Nazie', 'group': 'NURSES', 'row_order': 2},
        ]

        # Seed a pre-upgrade legacy ScheduleDocument (missing table_bbox & verified_matrix, with drifted cached row)
        self.app.config['AI_ANALYZER_ADAPTER'] = None
        img_buf = io.BytesIO()
        Image.new('RGB', (900, 650), color=(252, 252, 252)).save(img_buf, format='JPEG')

        mock_responses = [
            # 1. Stage 1 Overview on initial upload
            {
                'is_schedule_document': True,
                'has_explicit_legend': True,
                'schedule_format': 'roster_matrix',
                'document_title': 'NURSING STAFF SCHEDULE (DIALMED)',
                'organization_unit': 'MEDICINE WARD',
                'period_label': 'JANUARY 12-15',
                'table_bbox': [180, 45, 640, 955],
                'columns': cols,
                'legend': legend_list,
                'people': people_list,
            },
            # 2. Stage 1 Auto-Upgrade Overview when legacy doc lacked table_bbox
            {
                'is_schedule_document': True,
                'has_explicit_legend': True,
                'schedule_format': 'roster_matrix',
                'document_title': 'NURSING STAFF SCHEDULE (DIALMED)',
                'organization_unit': 'MEDICINE WARD',
                'period_label': 'JANUARY 12-15',
                'table_bbox': [180, 45, 640, 955],
                'columns': cols,
                'legend': legend_list,
                'people': people_list,
            },
            # 3. Stage 2 Pass 1 with deliberate right-edge row drift (Ticar has 3 shifts = 24h vs printed Total "16")
            {
                'codes': ['1:L', '2:X', '3:E', '4:L'],
                'total': '16',
            },
            # 4. Stage 2B Self-Healing Mathematical Audit Pass (fixes Ticar to ['X', 'L', 'L', 'X'] = 2 shifts = 16h!)
            {
                'codes': ['1:X', '2:L', '3:L', '4:X'],
                'total': '16',
            },
        ]

        with patch('app.schedule_import_service._call_gemini_structured_json', side_effect=mock_responses) as mocked_ai:
            up_res = self.maya.post(
                '/api/imports/upload',
                data={'file': (io.BytesIO(img_buf.getvalue()), 'jan_1_15.jpg'), 'calendar_id': str(cal_id)},
                content_type='multipart/form-data',
            )
            self.assertEqual(up_res.status_code, 201)
            doc_id = up_res.get_json()['document']['id']

            # Simulate pre-upgrade live DB state by stripping table_bbox & verified_matrix
            with self.app.app_context():
                db_doc = db.session.get(ScheduleDocument, doc_id)
                legacy_data = db_doc.get_analysis_data()
                legacy_data.pop('table_bbox', None)
                legacy_data.pop('verified_matrix', None)
                legacy_data['person_schedules'] = {
                    'Ticar, Erielle Nazie': {
                        'person_name': 'Ticar, Erielle Nazie',
                        'row_total_printed': '16',
                        'verification_note': 'legacy unverified',
                        'entries': [
                            {'iso_date': cols[0]['iso_date'], 'column_header': '1', 'code': 'L', 'label': 'LATE AFTERNOON', 'is_work_shift': True, 'all_day': False, 'start_time_24h': '15:00', 'end_time_24h': '23:00', 'ends_next_day': False, 'notes': ''},
                        ],
                    }
                }
                db_doc.set_analysis_data(legacy_data)
                db.session.commit()

            ext_res = self.maya.post(
                f'/api/imports/{doc_id}/extract-schedule',
                json={'person_name': 'Ticar, Erielle Nazie', 'tz_offset_minutes': tz_off},
            )
            self.assertEqual(ext_res.status_code, 200)
            self.assertEqual(mocked_ai.call_count, 4)
            ext_json = ext_res.get_json()
            self.assertEqual([e['code'] for e in ext_json['entries']], ['X', 'L', 'L', 'X'])
            self.assertEqual(ext_json['summary']['work_shifts_total'], 2)
            self.assertEqual(ext_json['summary']['off_duty_skipped_count'], 2)

            # Verify inline shift-code overrides during commit (promote col 1 X -> E, demote col 3 L -> X)
            e_entries = ext_json['entries']
            commit_res = self.maya.post(
                f'/api/imports/{doc_id}/commit',
                json={
                    'calendar_id': cal_id,
                    'person_name': 'Ticar, Erielle Nazie',
                    'include_name_in_title': True,
                    'reminder_minutes': 30,
                    'tz_offset_minutes': tz_off,
                    'selected_entry_keys': [e_entries[0]['entry_key'], e_entries[1]['entry_key']],
                    'entry_time_overrides': {
                        e_entries[0]['entry_key']: {
                            'code': 'E',
                            'label': 'EARLY MORNING (E)',
                            'is_work_shift': True,
                            'start_time_24h': '07:00',
                            'end_time_24h': '15:00',
                        },
                        e_entries[2]['entry_key']: {
                            'code': 'X',
                            'label': 'OFF DUTY',
                            'is_work_shift': False,
                        },
                    },
                },
            )
            self.assertEqual(commit_res.status_code, 201)
            created_evs = self.maya.get(f'/api/calendars/{cal_id}/events').get_json()
            self.assertEqual(len(created_evs), 2)
            self.assertEqual(created_evs[0]['title'], 'Erielle · EARLY MORNING (E)')
            self.assertEqual(created_evs[0]['start_time'], f'{cols[0]["iso_date"]}T07:00:00')
            self.assertEqual(created_evs[1]['title'], 'Erielle · LATE AFTERNOON (L)')
            self.assertEqual(created_evs[1]['start_time'], f'{cols[1]["iso_date"]}T15:00:00')
            self.assertTrue(created_evs[0]['alarm_mode'])

    def test_phone_alarm_mode_escalation_snooze_stop_and_5s_test(self):
        """Verify Phone Alarm Mode multi-burst lock-screen escalation, independent partner Stop, server-backed Snooze, and 5s test alarm."""
        import json as _json
        from app.models import ScheduledAlarmPush
        from app.push_service import process_queue_message, sweep_due_and_upcoming_reminders

        delivered = []

        def fake_sender(sub_info, encoded_data, priv_key, claim_email):
            delivered.append({
                'endpoint': sub_info['endpoint'],
                'payload': _json.loads(encoded_data),
            })

        self.app.config['VAPID_PUBLIC_KEY'] = 'BTestPublicKeyForAlarmMode1234567890'
        self.app.config['VAPID_PRIVATE_KEY'] = 'TestPrivateKeyForAlarmMode1234567890'
        self.app.config['WEBPUSH_SENDER'] = fake_sender

        self._register(self.maya, 'maya', 'pass1234', 'Maya Lin')
        self._register(self.alex, 'alex', 'pass1234', 'Alex Rivera')

        cal = self.maya.post('/api/calendars', json={'name': 'Alarm Sync', 'emoji': '⏰'}).get_json()
        cal_id = cal['id']
        self.alex.post('/api/calendars/join', json={'share_code': cal['share_code']})

        self.maya.post('/api/push/subscribe', json={
            'subscription': {
                'endpoint': 'https://fcm.googleapis.com/fcm/send/maya-android',
                'keys': {'p256dh': 'm_p256', 'auth': 'm_auth'},
            },
            'device_ua': 'Mozilla/5.0 (Linux; Android 15; Pixel 9 Mobile)',
        })
        self.alex.post('/api/push/subscribe', json={
            'subscription': {
                'endpoint': 'https://web.push.apple.com/alex-iphone',
                'keys': {'p256dh': 'a_p256', 'auth': 'a_auth'},
            },
            'device_ua': 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X)',
        })
        delivered.clear()

        tz_off = -480
        now_local = (utcnow_naive() - timedelta(minutes=tz_off)).replace(microsecond=0)
        shift_start = now_local + timedelta(minutes=30)
        shift_end = shift_start + timedelta(hours=8)

        # 1. Standard non-alarm event (alarm_mode=False) fires ONLY 1 single notification with 0 escalation bursts
        quiet_ev = self.maya.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Quiet Note Event',
            'start_time': shift_start.strftime('%Y-%m-%dT%H:%M:%S'),
            'end_time': shift_end.strftime('%Y-%m-%dT%H:%M:%S'),
            'reminder_minutes': 15,
            'alarm_mode': False,
            'tz_offset_minutes': tz_off,
        }).get_json()
        self.assertFalse(quiet_ev['alarm_mode'])
        delivered.clear()

        process_queue_message({
            'kind': 'event',
            'event_id': quiet_ev['id'],
            'occ_start': shift_start.strftime('%Y-%m-%dT%H:%M:%S'),
            'reminder_minutes': 15,
        }, self.app)
        self.assertEqual(len(delivered), 2)
        self.assertFalse(delivered[0]['payload']['alarm_mode'])
        with self.app.app_context():
            self.assertEqual(ScheduledAlarmPush.query.filter_by(event_id=quiet_ev['id']).count(), 0)
        delivered.clear()

        # 2. Urgent Alarm Mode event (alarm_mode=True) fires Burst 1/8 + schedules rapid Bursts 2..8 with unique tags
        alarm_ev = self.maya.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Early Morning Shift (E)',
            'start_time': shift_start.strftime('%Y-%m-%dT%H:%M:%S'),
            'end_time': shift_end.strftime('%Y-%m-%dT%H:%M:%S'),
            'reminder_minutes': 30,
            'alarm_mode': True,
            'tz_offset_minutes': tz_off,
        }).get_json()
        self.assertTrue(alarm_ev['alarm_mode'])
        # Burst 1/8 already fired immediately because start is +30m and reminder_minutes=30 (trigger is now!)
        alarm_pushes = [p for p in delivered if p['payload'].get('alarm_mode')]
        self.assertEqual(len(alarm_pushes), 2)
        alarm_key = alarm_pushes[0]['payload']['alarm_key']
        ack_token = alarm_pushes[0]['payload']['ack_token']
        self.assertTrue(ack_token)
        self.assertEqual(alarm_pushes[0]['payload']['burst_index'], 1)
        self.assertEqual(alarm_pushes[0]['payload']['total_bursts'], 8)
        self.assertTrue(alarm_pushes[0]['payload']['tag'].endswith('-b1'))
        delivered.clear()

        with self.app.app_context():
            pending_bursts = (
                ScheduledAlarmPush.query.filter_by(alarm_key=alarm_key, dispatched=False)
                .order_by(ScheduledAlarmPush.burst_index.asc())
                .all()
            )
            self.assertEqual([b.burst_index for b in pending_bursts], [2, 3, 4, 5, 6, 7, 8])
            # Make Burst 2 due right now
            pending_bursts[0].fire_at_utc = utcnow_naive() - timedelta(seconds=1)
            db.session.commit()

        # Burst 2/8 rings BOTH Maya and Alex with a unique -b2 tag so locked iOS/Android chime & vibrate again!
        self.assertEqual(sweep_due_and_upcoming_reminders(self.app), 2)
        self.assertEqual(len(delivered), 2)
        self.assertIn('RINGING (2/8)', delivered[0]['payload']['title'])
        self.assertTrue(delivered[0]['payload']['tag'].endswith('-b2'))
        delivered.clear()

        # 3. Locked-screen Service Worker WITHOUT session cookies taps "Stop Alarm" using HMAC ack_token + endpoint!
        cookieless_sw = self.app.test_client()
        bad_ack = cookieless_sw.post('/api/push/alarm-ack', json={'alarm_key': alarm_key, 'ack_token': 'forged'})
        self.assertEqual(bad_ack.status_code, 401)

        ack_res = cookieless_sw.post('/api/push/alarm-ack', json={
            'alarm_key': alarm_key,
            'ack_token': ack_token,
            'endpoint': 'https://fcm.googleapis.com/fcm/send/maya-android',
        })
        self.assertEqual(ack_res.status_code, 200)

        with self.app.app_context():
            b3 = ScheduledAlarmPush.query.filter_by(alarm_key=alarm_key, burst_index=3).first()
            b3.fire_at_utc = utcnow_naive() - timedelta(seconds=1)
            db.session.commit()

        self.assertEqual(sweep_due_and_upcoming_reminders(self.app), 1)
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0]['endpoint'], 'https://web.push.apple.com/alex-iphone')
        self.assertIn('RINGING (3/8)', delivered[0]['payload']['title'])
        delivered.clear()

        # 4. Alex's locked iPhone Service Worker taps "Snooze 5 min" using ack_token + endpoint (no session cookie!)
        snz_res = cookieless_sw.post('/api/push/alarm-snooze', json={
            'alarm_key': alarm_key,
            'ack_token': ack_token,
            'endpoint': 'https://web.push.apple.com/alex-iphone',
            'snooze_minutes': 5,
            'title': 'Early Morning Shift (E)',
            'body': 'Starts soon',
            'event_id': alarm_ev['id'],
        })
        self.assertEqual(snz_res.status_code, 200)
        snz_key = snz_res.get_json()['snooze_alarm_key']

        with self.app.app_context():
            b4 = ScheduledAlarmPush.query.filter_by(alarm_key=alarm_key, burst_index=4).first()
            b4.fire_at_utc = utcnow_naive() - timedelta(seconds=1)
            db.session.commit()

        # Original Burst 4/8 sends 0 pushes because Maya stopped and Alex snoozed!
        self.assertEqual(sweep_due_and_upcoming_reminders(self.app), 0)
        self.assertEqual(len(delivered), 0)

        # Fast-forward Alex's Snooze Burst 1/3 to now -> Alex's locked iPhone wakes up via Web Push!
        with self.app.app_context():
            snz_b1 = ScheduledAlarmPush.query.filter_by(alarm_key=snz_key, burst_index=1).first()
            self.assertIsNotNone(snz_b1)
            snz_b1.fire_at_utc = utcnow_naive() - timedelta(seconds=1)
            db.session.commit()

        self.assertEqual(sweep_due_and_upcoming_reminders(self.app), 1)
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0]['endpoint'], 'https://web.push.apple.com/alex-iphone')
        self.assertTrue(delivered[0]['payload']['alarm_mode'])
        delivered.clear()

        # 5. 5-Second Phone Test Ringing Alarm endpoint (/api/push/test-alarm) arms 3 bursts and obeys Stop
        test_alarm_res = self.maya.post('/api/push/test-alarm', json={'delay_seconds': 5})
        self.assertEqual(test_alarm_res.status_code, 202)
        test_key = test_alarm_res.get_json()['alarm_key']

        with self.app.app_context():
            tb1 = ScheduledAlarmPush.query.filter_by(alarm_key=test_key, burst_index=1).first()
            self.assertIsNotNone(tb1)
            tb1.fire_at_utc = utcnow_naive() - timedelta(seconds=1)
            db.session.commit()

        self.assertEqual(sweep_due_and_upcoming_reminders(self.app), 1)
        self.assertEqual(delivered[0]['endpoint'], 'https://fcm.googleapis.com/fcm/send/maya-android')
        self.assertIn('Calindar Phone Alarm Test', delivered[0]['payload']['title'])
        delivered.clear()

        # Stopping the test alarm immediately marks remaining test bursts dispatched
        self.maya.post('/api/push/alarm-ack', json={'alarm_key': test_key})
        with self.app.app_context():
            remaining_test = ScheduledAlarmPush.query.filter_by(alarm_key=test_key, dispatched=False).count()
            self.assertEqual(remaining_test, 0)

    def test_legacy_existing_prod_sqlite_events_migrate_to_alarm_mode(self):
        """Verify pre-existing production SQLite events (in Vercel Blob without alarm_mode) auto-upgrade to Alarm Mode and fire 8-burst alarms."""
        import json as _json
        import os
        import shutil
        import sqlite3
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import patch
        from flask import Flask
        from sqlalchemy.pool import NullPool
        import app.blob_sync as bs_mod
        from config import BASE_DIR
        from app.models import Event, ScheduledAlarmPush, db as models_db
        from app.push_service import process_queue_message, sweep_due_and_upcoming_reminders

        tmpdir = tempfile.mkdtemp()
        try:
            legacy_src = os.path.join(tmpdir, 'legacy_prod_blob.sqlite3')
            container_db = os.path.join(tmpdir, 'vercel_tmp_calindar.db').replace('\\', '/')

            # 1. Build a real pre-upgrade production SQLite database WITHOUT `alarm_mode`,
            #    `alarm_acks`, or `scheduled_alarm_pushes` (matching live commit 679385c).
            conn = sqlite3.connect(legacy_src)
            conn.executescript(
                """
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY,
                    username VARCHAR(40) NOT NULL UNIQUE,
                    display_name VARCHAR(60) NOT NULL,
                    password_hash VARCHAR(255) NOT NULL,
                    avatar_color VARCHAR(20) NOT NULL,
                    created_at DATETIME NOT NULL,
                    last_active DATETIME NOT NULL
                );
                CREATE TABLE calendars (
                    id INTEGER PRIMARY KEY,
                    name VARCHAR(100) NOT NULL,
                    description VARCHAR(250) NOT NULL,
                    color VARCHAR(20) NOT NULL,
                    emoji VARCHAR(16) NOT NULL,
                    share_code VARCHAR(12) NOT NULL UNIQUE,
                    created_at DATETIME NOT NULL
                );
                CREATE TABLE user_calendars (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    calendar_id INTEGER NOT NULL,
                    is_owner BOOLEAN NOT NULL,
                    joined_at DATETIME NOT NULL
                );
                CREATE TABLE push_subscriptions (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    endpoint TEXT NOT NULL UNIQUE,
                    p256dh VARCHAR(255) NOT NULL,
                    auth VARCHAR(255) NOT NULL,
                    user_agent VARCHAR(255) NOT NULL,
                    created_at DATETIME NOT NULL
                );
                CREATE TABLE events (
                    id INTEGER PRIMARY KEY,
                    calendar_id INTEGER NOT NULL,
                    created_by_id INTEGER,
                    title VARCHAR(200) NOT NULL,
                    description TEXT NOT NULL,
                    location VARCHAR(200) NOT NULL,
                    category VARCHAR(30) NOT NULL,
                    start_time DATETIME NOT NULL,
                    end_time DATETIME NOT NULL,
                    all_day BOOLEAN NOT NULL,
                    recurrence VARCHAR(20) NOT NULL,
                    recurrence_until DATETIME,
                    reminder_minutes INTEGER NOT NULL,
                    tz_offset_minutes INTEGER NOT NULL DEFAULT 0,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL
                );
                """
            )
            now_utc = utcnow_naive().replace(microsecond=0)
            tz_off = -480  # UTC+8
            shift1_local = (now_utc - timedelta(minutes=tz_off)) + timedelta(minutes=30)
            shift1_end = shift1_local + timedelta(hours=8)
            shift2_local = (now_utc - timedelta(minutes=tz_off)) + timedelta(days=5)
            shift2_end = shift2_local + timedelta(hours=8)
            quiet_local = (now_utc - timedelta(minutes=tz_off)) + timedelta(days=2)
            now_str = now_utc.strftime('%Y-%m-%d %H:%M:%S')

            conn.execute(
                "INSERT INTO users VALUES (1, 'erielle', 'Erielle', 'hash', '#C86D51', ?, ?)",
                (now_str, now_str),
            )
            conn.execute(
                "INSERT INTO calendars VALUES (1, 'HAPPYNINGS', '', '#4E7A65', '🌿', 'ABCD1234', ?)",
                (now_str,),
            )
            conn.execute(
                "INSERT INTO user_calendars VALUES (1, 1, 1, 1, ?)",
                (now_str,),
            )
            conn.execute(
                "INSERT INTO push_subscriptions VALUES (1, 1, 'https://web.push.apple.com/erielle-iphone', "
                "'p_key', 'a_key', 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X)', ?)",
                (now_str,),
            )
            # Event 10: Pre-existing shift starting in 30m with 30m reminder (due right now via pre-existing queue msg!)
            conn.execute(
                "INSERT INTO events VALUES (10, 1, 1, 'Erielle · LATE AFTERNOON (L)', '', 'Medicine Ward', "
                "'schedule', ?, ?, 0, 'none', NULL, 30, ?, ?, ?)",
                (
                    shift1_local.strftime('%Y-%m-%d %H:%M:%S'),
                    shift1_end.strftime('%Y-%m-%d %H:%M:%S'),
                    tz_off,
                    now_str,
                    now_str,
                ),
            )
            # Event 11: Pre-existing shift 5 days out (originally imported >7d ahead, now inside 7d Vercel Queue window!)
            conn.execute(
                "INSERT INTO events VALUES (11, 1, 1, 'Erielle · EARLY MORNING (E)', '', 'Medicine Ward', "
                "'schedule', ?, ?, 0, 'none', NULL, 120, ?, ?, ?)",
                (
                    shift2_local.strftime('%Y-%m-%d %H:%M:%S'),
                    shift2_end.strftime('%Y-%m-%d %H:%M:%S'),
                    tz_off,
                    now_str,
                    now_str,
                ),
            )
            # Event 12: Pre-existing "No reminder" (-1) event -> must migrate cleanly with alarm_mode=False
            conn.execute(
                "INSERT INTO events VALUES (12, 1, 1, 'Rest Day Note', '', '', "
                "'together', ?, ?, 1, 'none', NULL, -1, ?, ?, ?)",
                (
                    quiet_local.strftime('%Y-%m-%d 00:00:00'),
                    quiet_local.strftime('%Y-%m-%d 23:59:59'),
                    tz_off,
                    now_str,
                    now_str,
                ),
            )
            conn.commit()
            conn.close()

            with open(legacy_src, 'rb') as fp:
                legacy_bytes = fp.read()

            class FakeProdBlob:
                def __init__(self, initial_bytes: bytes):
                    self.files = {'db/state-001798345000000-abc123.sqlite3': initial_bytes}

                def query_blobs(self, *, prefix=''):
                    return [SimpleNamespace(pathname=k, size=len(v)) for k, v in sorted(self.files.items()) if k.startswith(prefix)]

                def get_blob(self, pathname, *, access='private'):
                    return SimpleNamespace(body=self.files[pathname])

                def put_blob(self, pathname, body, **kwargs):
                    self.files[pathname] = bytes(body)
                    return SimpleNamespace(pathname=pathname)

                def delete_blob(self, url_or_pathname):
                    keys = [url_or_pathname] if isinstance(url_or_pathname, str) else list(url_or_pathname)
                    for k in keys:
                        self.files.pop(k, None)

            fake_blob = FakeProdBlob(legacy_bytes)
            delivered = []

            prod_app = Flask(
                'app',
                static_folder=os.path.join(BASE_DIR, 'static'),
                template_folder=os.path.join(BASE_DIR, 'templates'),
            )
            prod_app.config.update(
                TESTING=True,
                SECRET_KEY='prod-vercel-secret',
                SQLALCHEMY_DATABASE_URI=f'sqlite:///{container_db}',
                SQLALCHEMY_TRACK_MODIFICATIONS=False,
                SQLALCHEMY_ENGINE_OPTIONS={'poolclass': NullPool},
                FORCE_BLOB_SYNC_FOR_TEST=True,
                BLOB_ADAPTER=fake_blob,
                VAPID_PUBLIC_KEY='BLegacyPub123',
                VAPID_PRIVATE_KEY='LegacyPriv123',
                WEBPUSH_SENDER=lambda sub, data, pk, em: delivered.append(_json.loads(data)),
            )
            models_db.init_app(prod_app)
            bs_mod.register_blob_sync(prod_app, models_db)

            # 2. Simulate Vercel Queue delivering a pre-existing reminder message (queued BEFORE deploy!)
            sent = process_queue_message({
                'kind': 'event',
                'event_id': 10,
                'occ_start': shift1_local.strftime('%Y-%m-%dT%H:%M:%S'),
                'reminder_minutes': 30,
            }, prod_app)
            self.assertEqual(sent, 1)
            self.assertEqual(len(delivered), 1)
            self.assertTrue(delivered[0]['alarm_mode'])
            self.assertEqual(delivered[0]['total_bursts'], 8)
            self.assertTrue(delivered[0]['tag'].endswith('-b1'))
            self.assertTrue(len(delivered[0]['ack_token']) >= 16)

            with prod_app.app_context():
                ev10 = models_db.session.get(Event, 10)
                ev11 = models_db.session.get(Event, 11)
                ev12 = models_db.session.get(Event, 12)
                self.assertTrue(ev10.alarm_mode)
                self.assertTrue(ev11.alarm_mode)
                self.assertFalse(ev12.alarm_mode)
                self.assertFalse(ev12.to_dict()['alarm_mode'])
                # 7 follow-up bursts (-b2..-b8) armed for pre-existing Event 10!
                self.assertEqual(
                    ScheduledAlarmPush.query.filter_by(event_id=10, dispatched=False).count(),
                    7,
                )

                # 3. Verify 7-day rolling sweep arms pre-existing Event 11 (5 days out) with matching -r{rev} key
                enqueued_calls = []
                with patch('app.push_service._enqueue_vercel_reminder', side_effect=lambda **kw: enqueued_calls.append(kw) or True):
                    sweep_due_and_upcoming_reminders(prod_app, enqueue_upcoming_on_vercel=True)
                self.assertEqual(len(enqueued_calls), 1)
                self.assertEqual(enqueued_calls[0]['payload']['event_id'], 11)
                self.assertIn('-r', enqueued_calls[0]['idempotency_key'])

                models_db.session.remove()
                models_db.engine.dispose()
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
