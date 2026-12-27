import base64
import hashlib
import json
import os
import secrets
import tempfile
from datetime import timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from dotenv import load_dotenv
from sqlalchemy.pool import NullPool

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


def _generate_vapid_pair() -> tuple[str, str]:
    from cryptography.hazmat.primitives import serialization
    from py_vapid import Vapid01

    v = Vapid01()
    v.generate_keys()
    raw_pub = v.public_key.public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    pub = base64.urlsafe_b64encode(raw_pub).decode('ascii').rstrip('=')
    priv_num = v.private_key.private_numbers().private_value
    priv = base64.urlsafe_b64encode(priv_num.to_bytes(32, 'big')).decode('ascii').rstrip('=')
    return pub, priv


def _load_or_create_vapid_keys() -> tuple[str, str]:
    env_pub = os.environ.get('VAPID_PUBLIC_KEY', '').strip()
    env_priv = os.environ.get('VAPID_PRIVATE_KEY', '').strip()
    if env_pub and env_priv:
        return env_pub, env_priv

    vapid_file = os.path.join(WRITABLE_DIR, '.vapid_keys.json')
    if os.path.exists(vapid_file):
        try:
            with open(vapid_file, 'r', encoding='utf-8') as f:
                saved = json.load(f)
                if saved.get('public_key') and saved.get('private_key'):
                    return saved['public_key'], saved['private_key']
        except (OSError, ValueError):
            pass

    pub, priv = _generate_vapid_pair()
    try:
        with open(vapid_file, 'w', encoding='utf-8') as f:
            json.dump({'public_key': pub, 'private_key': priv}, f)
    except OSError:
        pass
    return pub, priv


_VAPID_PUB, _VAPID_PRIV = _load_or_create_vapid_keys()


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


def _resolve_engine_options() -> dict:
    if IS_VERCEL and not _has_external_postgres():
        return {'poolclass': NullPool}
    return {
        'pool_pre_ping': True,
        'pool_recycle': 280,
    }


class Config:
    SECRET_KEY = _load_or_create_secret_key()
    SQLALCHEMY_DATABASE_URI = _resolve_database_uri()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = _resolve_engine_options()
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024

    GEMINI_API_KEY = (
        os.environ.get('GEMINI_API_KEY', '').strip()
        or os.environ.get('GOOGLE_API_KEY', '').strip()
    )
    GEMINI_MODEL = os.environ.get('GEMINI_MODEL', 'gemini-3-flash-preview').strip() or 'gemini-3-flash-preview'

    SESSION_COOKIE_NAME = 'calindar_session'
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', IS_VERCEL)
    PERMANENT_SESSION_LIFETIME = timedelta(days=30)

    CORS_ORIGINS = os.environ.get('CORS_ORIGINS', '*')
    RATE_LIMIT_ENABLED = True
    REALTIME_MODE = os.environ.get('REALTIME_MODE', 'polling' if IS_VERCEL else 'socketio')

    VAPID_PUBLIC_KEY = _VAPID_PUB
    VAPID_PRIVATE_KEY = _VAPID_PRIV
    VAPID_CLAIM_EMAIL = os.environ.get('VAPID_CLAIM_EMAIL', 'mailto:alerts@calindar.app')


class DevelopmentConfig(Config):
    DEBUG = True


class ProductionConfig(Config):
    DEBUG = False
    SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', IS_VERCEL)


class TestingConfig(Config):
    TESTING = True
    DEBUG = False
    SECRET_KEY = 'test-secret-key-for-unit-tests'
    SQLALCHEMY_DATABASE_URI = 'sqlite:///:memory:'
    SQLALCHEMY_ENGINE_OPTIONS = {}
    SESSION_COOKIE_SECURE = False
    RATE_LIMIT_ENABLED = True
    REALTIME_MODE = 'socketio'


config = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'testing': TestingConfig,
    'default': ProductionConfig if IS_VERCEL else DevelopmentConfig,
}
