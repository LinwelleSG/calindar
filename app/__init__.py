import hashlib
import logging
import mimetypes
import os
import time
from flask import Flask, jsonify, request
from flask_socketio import SocketIO
from sqlalchemy import event
from sqlalchemy.engine import Engine
from werkzeug.middleware.proxy_fix import ProxyFix
from config import BASE_DIR, IS_VERCEL, config

# Ensure accurate MIME types across Windows & minimal container registries
# (Windows Registry often maps .js to text/plain, which browsers block under X-Content-Type-Options: nosniff)
mimetypes.add_type('application/javascript', '.js')
mimetypes.add_type('application/javascript', '.mjs')
mimetypes.add_type('text/css', '.css')
mimetypes.add_type('image/svg+xml', '.svg')
mimetypes.add_type('image/png', '.png')
mimetypes.add_type('application/manifest+json', '.webmanifest')

socketio = SocketIO()


@event.listens_for(Engine, 'connect')
def _configure_sqlite_connection(dbapi_connection, _connection_record):
    """Configure SQLite foreign keys, busy timeout, and journal mode."""
    module_name = type(dbapi_connection).__module__
    if 'sqlite' in module_name:
        cursor = dbapi_connection.cursor()
        cursor.execute('PRAGMA foreign_keys=ON;')
        cursor.execute('PRAGMA busy_timeout=5000;')
        try:
            if IS_VERCEL:
                # Single-file rollback journal keeps /tmp/calindar.db self-contained for Blob sync
                cursor.execute('PRAGMA journal_mode=DELETE;')
            else:
                cursor.execute('PRAGMA journal_mode=WAL;')
                cursor.execute('PRAGMA synchronous=NORMAL;')
        except Exception:
            pass
        cursor.close()


def create_app(config_name: str | None = None) -> Flask:
    app = Flask(
        __name__,
        static_folder=os.path.join(BASE_DIR, 'static'),
        template_folder=os.path.join(BASE_DIR, 'templates'),
    )

    resolved_config = config_name or os.environ.get('FLASK_ENV', 'default')
    if resolved_config not in config:
        resolved_config = 'default'
    app.config.from_object(config[resolved_config])

    # Support reverse proxies (Nginx, Cloudflare, Render, Railway, Fly.io, Docker)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    if not app.debug and not app.testing:
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        )

    from app.models import db, ensure_schema_ready
    db.init_app(app)

    cors_origins = app.config.get('CORS_ORIGINS', '*')
    if isinstance(cors_origins, str) and ',' in cors_origins:
        cors_origins = [o.strip() for o in cors_origins.split(',') if o.strip()]

    socketio.init_app(
        app,
        cors_allowed_origins=cors_origins,
        async_mode='threading',
        ping_interval=25,
        ping_timeout=60,
        logger=False,
        engineio_logger=False,
    )

    from app.api import api_bp
    from app.main import main_bp
    from app.blob_sync import register_blob_sync
    from app.socket_events import register_socket_events
    from app.security import apply_security_headers, rate_limiter, verify_same_origin_for_mutations

    if app.testing:
        rate_limiter.clear()

    register_socket_events(socketio)
    app.register_blueprint(api_bp, url_prefix='/api')
    app.register_blueprint(main_bp)

    app.before_request(verify_same_origin_for_mutations)

    @app.before_request
    def _bind_vercel_oidc_request_headers():
        if IS_VERCEL:
            try:
                from vercel.headers import set_headers
                set_headers(dict(request.headers))
            except Exception:
                pass

    register_blob_sync(app, db)
    app.after_request(apply_security_headers)

    with app.app_context():
        ensure_schema_ready(db)

    from app.push_service import start_local_reminder_worker
    start_local_reminder_worker(app)

    _hash_cache: dict[str, tuple[float, int, str]] = {}

    @app.template_filter('cache_bust')
    def cache_bust_filter(filename: str) -> str:
        """Return a content-addressed `/static/v/<sha256>/<filename>` URL so Vercel's fixed mtime=1540000000 never serves stale cached JS/CSS on phones."""
        clean_rel = filename.lstrip('/')
        if clean_rel.startswith('static/'):
            clean_rel = clean_rel[len('static/'):]
        try:
            file_path = os.path.join(app.static_folder, clean_rel.replace('/', os.sep))
            st = os.stat(file_path)
            cached = _hash_cache.get(file_path)
            if cached and cached[0] == st.st_mtime and cached[1] == st.st_size:
                digest = cached[2]
            else:
                with open(file_path, 'rb') as fp:
                    digest = hashlib.sha256(fp.read()).hexdigest()[:12]
                _hash_cache[file_path] = (st.st_mtime, st.st_size, digest)
            return f'/static/v/{digest}/{clean_rel}'
        except OSError:
            return f'/static/{clean_rel}?v={int(time.time())}'

    @app.errorhandler(404)
    def handle_404(err):
        if request.path.startswith('/api/'):
            return jsonify({'error': 'Resource not found'}), 404
        return err

    @app.errorhandler(405)
    def handle_405(err):
        if request.path.startswith('/api/'):
            return jsonify({'error': 'Method not allowed'}), 405
        return err

    @app.errorhandler(413)
    def handle_413(err):
        if request.path.startswith('/api/'):
            return jsonify({'error': 'Request payload is too large'}), 413
        return err

    @app.errorhandler(500)
    def handle_500(err):
        app.logger.exception('Unhandled server error: %s', err)
        if request.path.startswith('/api/'):
            return jsonify({'error': 'Internal server error'}), 500
        return err

    return app
