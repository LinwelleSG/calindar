import unittest
from app import create_app, socketio
from app.models import db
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


if __name__ == '__main__':
    unittest.main()
