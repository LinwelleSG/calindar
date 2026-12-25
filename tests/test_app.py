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

        self.assertEqual(self.stranger.get(f'/api/calendars/{cal_id}/events').status_code, 403)
        self.assertEqual(self.stranger.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Intrusion',
            'start_time': '2026-12-26T18:00:00',
            'end_time': '2026-12-26T19:00:00',
        }).status_code, 403)

        ev1 = self.maya.post('/api/events', json={
            'calendar_id': cal_id,
            'title': 'Our Anniversary',
            'category': 'celebration',
            'all_day': True,
            'start_time': '2026-12-28T00:00:00',
            'end_time': '2026-12-28T23:59:59',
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
            'start_time': '2026-12-26T19:30:00',
            'end_time': '2026-12-26T21:30:00',
            'reminder_minutes': 30,
        })
        self.assertEqual(ev2.status_code, 201)
        ev2_id = ev2.get_json()['id']
        self.assertEqual(ev2.get_json()['creator']['display_name'], 'Alex')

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
            'due_at': '2026-12-26T17:00:00',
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

        self.maya.post('/api/events', json={
            'calendar_id': cal['id'],
            'title': 'Weekend Roadtrip',
            'start_time': '2026-12-27T09:00:00',
            'end_time': '2026-12-28T18:00:00',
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


if __name__ == '__main__':
    unittest.main()
