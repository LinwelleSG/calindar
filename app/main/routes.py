import os
from datetime import datetime, timezone
from flask import current_app, jsonify, redirect, render_template, send_from_directory
from . import main_bp
from app.blob_sync import get_storage_mode
from app.models import db, normalize_share_code


@main_bp.route('/')
def index():
    realtime_mode = current_app.config.get('REALTIME_MODE', 'socketio')
    vapid_public_key = current_app.config.get('VAPID_PUBLIC_KEY', '')
    return render_template(
        'index.html',
        realtime_mode=realtime_mode,
        vapid_public_key=vapid_public_key,
    )


@main_bp.route('/static/v/<version>/<path:filename>')
def versioned_static(version: str, filename: str):
    """Serve content-hashed static assets that bypass any stale mobile SW or CDN cache."""
    response = send_from_directory(current_app.static_folder, filename)
    response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    return response


@main_bp.route('/join/<share_code>')
@main_bp.route('/calendar/<share_code>')
def shared_invite_redirect(share_code: str):
    clean = normalize_share_code(share_code)
    if clean:
        return redirect(f'/?join={clean}')
    return redirect('/')


@main_bp.route('/favicon.ico')
def favicon():
    icons_dir = os.path.join(current_app.static_folder, 'icons')
    return send_from_directory(icons_dir, 'favicon-32x32.png', mimetype='image/png')


@main_bp.route('/sw.js')
def service_worker():
    response = send_from_directory(current_app.static_folder, 'sw.js', mimetype='application/javascript')
    response.headers['Service-Worker-Allowed'] = '/'
    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return response


@main_bp.route('/manifest.json')
def manifest():
    response = jsonify({
        'id': '/',
        'name': 'Calindar — Shared Partner Calendar',
        'short_name': 'Calindar',
        'description': 'A lightweight reminder and shared calendar app designed for partners.',
        'start_url': '/?source=pwa',
        'scope': '/',
        'display': 'standalone',
        'display_override': ['standalone', 'minimal-ui'],
        'orientation': 'any',
        'background_color': '#FAF7F2',
        'theme_color': '#C86D51',
        'categories': ['productivity', 'lifestyle'],
        'icons': [
            {
                'src': '/static/icons/icon-192x192.png',
                'sizes': '192x192',
                'type': 'image/png',
                'purpose': 'any',
            },
            {
                'src': '/static/icons/icon-512x512.png',
                'sizes': '512x512',
                'type': 'image/png',
                'purpose': 'any',
            },
            {
                'src': '/static/icons/icon-maskable-192x192.png',
                'sizes': '192x192',
                'type': 'image/png',
                'purpose': 'maskable',
            },
            {
                'src': '/static/icons/icon-maskable-512x512.png',
                'sizes': '512x512',
                'type': 'image/png',
                'purpose': 'maskable',
            },
        ],
        'shortcuts': [
            {
                'name': 'New Event',
                'short_name': 'New Event',
                'description': 'Schedule a shared plan or date',
                'url': '/?action=new-event',
                'icons': [{'src': '/static/icons/icon-192x192.png', 'sizes': '192x192', 'type': 'image/png'}],
            },
            {
                'name': 'Shared Reminders',
                'short_name': 'Reminders',
                'description': 'Open your synced partner checklist',
                'url': '/?action=reminders',
                'icons': [{'src': '/static/icons/icon-192x192.png', 'sizes': '192x192', 'type': 'image/png'}],
            },
        ],
    })
    response.headers['Content-Type'] = 'application/manifest+json; charset=utf-8'
    return response


@main_bp.route('/health')
def health_check():
    try:
        db.session.execute(db.text('SELECT 1'))
        db_status = 'connected'
        code = 200
    except Exception as exc:
        db_status = f'error: {str(exc)[:100]}'
        code = 500
    if code == 200:
        from app.push_service import maybe_sweep_on_request
        maybe_sweep_on_request(current_app._get_current_object())
    return jsonify({
        'status': 'healthy' if code == 200 else 'degraded',
        'database': db_status,
        'storage': get_storage_mode(current_app),
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'version': '2.3.0',
    }), code
