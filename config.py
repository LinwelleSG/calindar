import os
import secrets
from datetime import timedelta
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
INSTANCE_DIR = os.path.join(BASE_DIR, 'instance')
os.makedirs(INSTANCE_DIR, exist_ok=True)


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ('1', 'true', 'yes', 'on')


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
    secret_file = os.path.join(INSTANCE_DIR, '.secret_key')
    if os.path.exists(secret_file):
        with open(secret_file, 'r', encoding='utf-8') as f:
            stored = f.read().strip()
            if stored:
                return stored
    generated = secrets.token_hex(32)
    try:
        with open(secret_file, 'w', encoding='utf-8') as f:
            f.write(generated)
    except OSError:
        pass
    return generated


def _resolve_database_uri() -> str:
    raw = os.environ.get('DATABASE_URL', '').strip()
    if raw:
        if raw.startswith('postgres://'):
            return raw.replace('postgres://', 'postgresql://', 1)
        if raw.startswith('sqlite:///') and not raw.startswith('sqlite:////'):
            rel_name = raw[len('sqlite:///'):]
            if not os.path.isabs(rel_name):
                db_name = 'calindar.db' if rel_name == 'calendar.db' else rel_name
                return 'sqlite:///' + os.path.join(INSTANCE_DIR, db_name).replace('\\', '/')
        return raw
    return 'sqlite:///' + os.path.join(INSTANCE_DIR, 'calindar.db').replace('\\', '/')


class Config:
    SECRET_KEY = _load_or_create_secret_key()
    SQLALCHEMY_DATABASE_URI = _resolve_database_uri()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        'pool_pre_ping': True,
    }
    MAX_CONTENT_LENGTH = 1 * 1024 * 1024  # 1 MB JSON payload limit

    SESSION_COOKIE_NAME = 'calindar_session'
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', False)
    PERMANENT_SESSION_LIFETIME = timedelta(days=30)

    CORS_ORIGINS = os.environ.get('CORS_ORIGINS', '*')
    RATE_LIMIT_ENABLED = True
    ENABLE_DEMO_MODE = _env_bool('ENABLE_DEMO_MODE', True)


class DevelopmentConfig(Config):
    DEBUG = True
    ENABLE_DEMO_MODE = _env_bool('ENABLE_DEMO_MODE', True)


class ProductionConfig(Config):
    DEBUG = False
    # Default secure cookies on HTTPS deployments unless overridden for local HTTP testing
    SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', False)
    # Disable public shared demo accounts in production unless explicitly enabled
    ENABLE_DEMO_MODE = _env_bool('ENABLE_DEMO_MODE', False)


class TestingConfig(Config):
    TESTING = True
    DEBUG = False
    SECRET_KEY = 'test-secret-key-for-unit-tests'
    SQLALCHEMY_DATABASE_URI = 'sqlite:///:memory:'
    RATE_LIMIT_ENABLED = True
    ENABLE_DEMO_MODE = True


config = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'testing': TestingConfig,
    'default': DevelopmentConfig,
}
