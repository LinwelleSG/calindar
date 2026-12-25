import hashlib
import os
import secrets
import tempfile
from datetime import timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
IS_VERCEL = bool(os.environ.get('VERCEL'))


def _resolve_writable_dir() -> str:
    if IS_VERCEL:
        return tempfile.gettempdir()
    candidate = os.path.join(BASE_DIR, 'instance')
    try:
        os.makedirs(candidate, exist_ok=True)
        test_path = os.path.join(candidate, '.write_probe')
        with open(test_path, 'w', encoding='utf-8') as f:
            f.write('ok')
        os.remove(test_path)
        return candidate
    except OSError:
        return tempfile.gettempdir()


WRITABLE_DIR = _resolve_writable_dir()


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ('1', 'true', 'yes', 'on')


def _raw_external_db_url() -> str:
    for key in ('DATABASE_URL', 'POSTGRES_URL', 'POSTGRES_PRISMA_URL', 'POSTGRES_URL_NON_POOLING'):
        val = os.environ.get(key, '').strip()
        if val and not val.startswith('sqlite:///calendar.db') and not val.startswith('sqlite:///calindar.db'):
            return val
    return os.environ.get('DATABASE_URL', '').strip()


def _has_external_postgres() -> bool:
    raw = _raw_external_db_url()
    return raw.startswith(('postgres://', 'postgresql://', 'mysql://'))


def _load_or_create_secret_key() -> str:
    env_key = os.environ.get('SECRET_KEY', '').strip()
    placeholders = {
        '',
        'your-secret-key-change-this',
        'your-very-secret-key-change-this-in-production',
        'change-this-to-a-long-random-secret-key',
    }
    if env_key not in placeholders:
        return env_key

    # On stateless serverless platforms (Vercel), derive a deterministic fallback key
    # across cold instances when SECRET_KEY is not yet configured in project env vars.
    if IS_VERCEL:
        seed = '|'.join([
            'calindar-vercel-fallback-v1',
            os.environ.get('VERCEL_PROJECT_ID', ''),
            os.environ.get('VERCEL_GIT_REPO_SLUG', 'calindar'),
            os.environ.get('POSTGRES_URL', ''),
        ])
        return hashlib.sha256(seed.encode('utf-8')).hexdigest()

    secret_file = os.path.join(WRITABLE_DIR, '.secret_key')
    if os.path.exists(secret_file):
        try:
            with open(secret_file, 'r', encoding='utf-8') as f:
                stored = f.read().strip()
                if stored:
                    return stored
        except OSError:
            pass

    generated = secrets.token_hex(32)
    try:
        with open(secret_file, 'w', encoding='utf-8') as f:
            f.write(generated)
    except OSError:
        pass
    return generated


_UNSUPPORTED_PSYCOPG2_PARAMS = {
    'supa',
    'pgbouncer',
    'schema',
    'connection_limit',
    'pool_timeout',
    'statement_cache_size',
}


def _sanitize_postgres_uri(uri: str) -> str:
    normalized = uri.replace('postgres://', 'postgresql://', 1) if uri.startswith('postgres://') else uri
    parts = urlsplit(normalized)
    if not parts.query:
        return normalized
    clean_pairs = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _UNSUPPORTED_PSYCOPG2_PARAMS
    ]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(clean_pairs), parts.fragment))


def _resolve_database_uri() -> str:
    raw = _raw_external_db_url()
    if raw:
        if raw.startswith(('postgres://', 'postgresql://')):
            return _sanitize_postgres_uri(raw)
        if raw.startswith('sqlite:///') and not raw.startswith('sqlite:////'):
            rel_name = raw[len('sqlite:///'):]
            if not os.path.isabs(rel_name):
                db_name = 'calindar.db' if rel_name == 'calendar.db' else rel_name
                return 'sqlite:///' + os.path.join(WRITABLE_DIR, db_name).replace('\\', '/')
        return raw
    return 'sqlite:///' + os.path.join(WRITABLE_DIR, 'calindar.db').replace('\\', '/')


class Config:
    SECRET_KEY = _load_or_create_secret_key()
    SQLALCHEMY_DATABASE_URI = _resolve_database_uri()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        'pool_pre_ping': True,
        'pool_recycle': 280,
    }
    MAX_CONTENT_LENGTH = 1 * 1024 * 1024  # 1 MB JSON payload limit

    SESSION_COOKIE_NAME = 'calindar_session'
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', IS_VERCEL)
    PERMANENT_SESSION_LIFETIME = timedelta(days=30)

    CORS_ORIGINS = os.environ.get('CORS_ORIGINS', '*')
    RATE_LIMIT_ENABLED = True
    REALTIME_MODE = os.environ.get('REALTIME_MODE', 'polling' if IS_VERCEL else 'socketio')
    ENABLE_DEMO_MODE = _env_bool('ENABLE_DEMO_MODE', True)


class DevelopmentConfig(Config):
    DEBUG = True
    ENABLE_DEMO_MODE = _env_bool('ENABLE_DEMO_MODE', True)


class ProductionConfig(Config):
    DEBUG = False
    SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', IS_VERCEL)
    # On Vercel without an external DB attached yet, keep 1-click demo available unless overridden
    ENABLE_DEMO_MODE = _env_bool('ENABLE_DEMO_MODE', IS_VERCEL and not _has_external_postgres())


class TestingConfig(Config):
    TESTING = True
    DEBUG = False
    SECRET_KEY = 'test-secret-key-for-unit-tests'
    SQLALCHEMY_DATABASE_URI = 'sqlite:///:memory:'
    SESSION_COOKIE_SECURE = False
    RATE_LIMIT_ENABLED = True
    REALTIME_MODE = 'socketio'
    ENABLE_DEMO_MODE = True


config = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'testing': TestingConfig,
    'default': ProductionConfig if IS_VERCEL else DevelopmentConfig,
}
