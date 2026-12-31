"""
Cloud-persisted SQLite synchronization backed by private Vercel Blob storage.

When deployed to Vercel without an external Postgres database, serverless containers
have isolated ephemeral `/tmp` directories. Whenever `BLOB_READ_WRITE_TOKEN` (or
Vercel Blob OIDC) is configured, this module transparently syncs `/tmp/calindar.db`
with private Vercel Blob storage using immutable versioned snapshot keys
(`db/state-<epoch_ms>-<rand>.sqlite3`), eliminating CDN cache staleness and sharing
state across all serverless instances and cold starts.
"""

import logging
import os
import secrets
import sqlite3
import threading
import time
from flask import Flask, g, has_request_context, request

logger = logging.getLogger(__name__)

BLOB_PREFIX = 'db/state-'
_sync_lock = threading.Lock()
_loaded_by_db_path: dict[str, str] = {}
_known_remote_keys_by_db: dict[str, set[str]] = {}
_last_pull_check_mono: dict[str, float] = {}


def _sqlite_file_from_uri(uri: str) -> str | None:
    if not uri.startswith('sqlite:///') or uri == 'sqlite:///:memory:':
        return None
    path = uri[len('sqlite:///'):]
    if os.name != 'nt' and not path.startswith('/'):
        path = '/' + path
    return path


def is_blob_sync_active(app: Flask) -> bool:
    if app.testing:
        return bool(app.config.get('FORCE_BLOB_SYNC_FOR_TEST'))
    uri = app.config.get('SQLALCHEMY_DATABASE_URI', '')
    if not _sqlite_file_from_uri(uri):
        return False
    # Activate on Vercel (or if explicitly opted in locally via ENABLE_BLOB_SQLITE_SYNC=true)
    has_creds = bool(
        os.environ.get('BLOB_READ_WRITE_TOKEN')
        or (os.environ.get('VERCEL') and os.environ.get('BLOB_STORE_ID'))
    )
    if not has_creds:
        return False
    if os.environ.get('VERCEL'):
        return True
    return os.environ.get('ENABLE_BLOB_SQLITE_SYNC', '').strip().lower() in ('1', 'true', 'yes')


def get_storage_mode(app: Flask) -> str:
    uri = app.config.get('SQLALCHEMY_DATABASE_URI', '')
    if uri.startswith(('postgresql://', 'postgres://')):
        return 'postgresql'
    if is_blob_sync_active(app):
        return 'vercel-blob-sqlite'
    return 'sqlite'


def _get_blob_adapter(app: Flask):
    custom = app.config.get('BLOB_ADAPTER')
    if custom is not None:
        return custom
    from vercel.blob import sync as vercel_blob_sync
    return vercel_blob_sync


def _export_clean_sqlite_bytes(db_path: str) -> bytes:
    snap_path = f'{db_path}.snap.{secrets.token_hex(4)}'
    try:
        src = sqlite3.connect(db_path, timeout=10)
        dst = sqlite3.connect(snap_path)
        with dst:
            src.backup(dst)
        dst.close()
        src.close()
        with open(snap_path, 'rb') as f:
            return f.read()
    finally:
        if os.path.exists(snap_path):
            try:
                os.remove(snap_path)
            except OSError:
                pass


def pull_latest_snapshot(app: Flask, db, is_read_only: bool = False) -> None:
    db_path = _sqlite_file_from_uri(app.config['SQLALCHEMY_DATABASE_URI'])
    if not db_path:
        return

    now_mono = time.monotonic()
    if (
        is_read_only
        and not app.testing
        and os.path.exists(db_path)
        and _loaded_by_db_path.get(db_path)
        and (now_mono - _last_pull_check_mono.get(db_path, -1000.0)) < 1.5
    ):
        return

    adapter = _get_blob_adapter(app)
    with _sync_lock:
        try:
            blobs = list(adapter.query_blobs(prefix=BLOB_PREFIX))
            _last_pull_check_mono[db_path] = time.monotonic()
        except Exception as exc:
            logger.warning('Vercel Blob list failed during pull: %s', exc)
            return

        if not blobs:
            _known_remote_keys_by_db[db_path] = set()
            return

        _known_remote_keys_by_db[db_path] = {b.pathname for b in blobs}
        latest = max(blobs, key=lambda b: b.pathname)
        if _loaded_by_db_path.get(db_path) == latest.pathname and os.path.exists(db_path):
            return

        try:
            downloaded = adapter.get_blob(latest.pathname, access='private')
            payload = downloaded.body
            if not payload:
                return

            db.session.remove()
            db.engine.dispose()

            os.makedirs(os.path.dirname(db_path), exist_ok=True)
            for sidecar in (f'{db_path}-wal', f'{db_path}-shm'):
                if os.path.exists(sidecar):
                    try:
                        os.remove(sidecar)
                    except OSError:
                        pass

            tmp_path = f'{db_path}.incoming.{secrets.token_hex(4)}'
            with open(tmp_path, 'wb') as f:
                f.write(payload)
            os.replace(tmp_path, db_path)

            from app.models import ensure_schema_ready
            ensure_schema_ready(db)
            _loaded_by_db_path[db_path] = latest.pathname
        except Exception as exc:
            logger.error('Failed to restore SQLite snapshot from Vercel Blob: %s', exc)


def push_latest_snapshot(app: Flask, db) -> None:
    db_path = _sqlite_file_from_uri(app.config['SQLALCHEMY_DATABASE_URI'])
    if not db_path or not os.path.exists(db_path):
        return

    adapter = _get_blob_adapter(app)
    with _sync_lock:
        try:
            db.session.remove()
            db.engine.dispose()

            known_keys = _known_remote_keys_by_db.get(db_path)
            if known_keys is None:
                known_keys = {b.pathname for b in adapter.query_blobs(prefix=BLOB_PREFIX)}

            snap_bytes = _export_clean_sqlite_bytes(db_path)
            new_key = f'{BLOB_PREFIX}{int(time.time() * 1000):015d}-{secrets.token_hex(3)}.sqlite3'

            uploaded = adapter.put_blob(
                new_key,
                snap_bytes,
                access='private',
                content_type='application/vnd.sqlite3',
                add_random_suffix=False,
                allow_overwrite=True,
            )
            _loaded_by_db_path[db_path] = uploaded.pathname
            _last_pull_check_mono[db_path] = time.monotonic()

            stale_keys = [k for k in known_keys if k != uploaded.pathname]
            _known_remote_keys_by_db[db_path] = {uploaded.pathname}

            if stale_keys:
                if app.testing:
                    try:
                        adapter.delete_blob(stale_keys)
                    except Exception as cleanup_exc:
                        logger.debug('Old blob cleanup skipped: %s', cleanup_exc)
                else:
                    def _cleanup_old(keys_to_delete: list[str]):
                        try:
                            adapter.delete_blob(keys_to_delete)
                        except Exception as cleanup_exc:
                            logger.debug('Async blob cleanup skipped: %s', cleanup_exc)

                    threading.Thread(target=_cleanup_old, args=(stale_keys,), daemon=True).start()
        except Exception as exc:
            logger.error('Failed to upload SQLite snapshot to Vercel Blob: %s', exc)


def flush_blob_snapshot_now(app: Flask, db) -> None:
    """
    Immediately upload committed SQLite state to Vercel Blob BEFORE dispatching
    external Web Pushes or Vercel Queue jobs so partner containers & queue workers
    always read the newly committed rows with zero race window.
    """
    if not is_blob_sync_active(app):
        return
    push_latest_snapshot(app, db)
    if has_request_context():
        g._blob_pushed_clean = True


def mark_blob_snapshot_dirty() -> None:
    """Mark request-scoped Blob state dirty if post-commit side effects wrote additional DB rows."""
    if has_request_context():
        g._blob_pushed_clean = False


def register_blob_sync(app: Flask, db) -> None:
    @app.before_request
    def _blob_before_request():
        if not is_blob_sync_active(app):
            return None
        g._blob_pushed_clean = False
        if request.path.startswith('/api/') or request.path == '/health':
            is_ro = request.method in ('GET', 'HEAD', 'OPTIONS')
            pull_latest_snapshot(app, db, is_read_only=is_ro)
        return None

    @app.after_request
    def _blob_after_request(response):
        if not is_blob_sync_active(app):
            return response
        if getattr(g, '_blob_pushed_clean', False):
            return response
        if (
            request.path.startswith('/api/')
            and request.method in ('POST', 'PUT', 'PATCH', 'DELETE')
            and response.status_code < 400
        ):
            if request.path == '/api/auth/logout':
                body = response.get_json(silent=True) or {}
                if not body.get('unsubscribed_device'):
                    return response
            push_latest_snapshot(app, db)
        return response
