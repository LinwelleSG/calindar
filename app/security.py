from collections import defaultdict, deque
from functools import wraps
import threading
import time
from urllib.parse import urlparse
from flask import current_app, jsonify, request


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter per (bucket, client_ip)."""

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()

    def allow(self, bucket: str, client_ip: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        key = (bucket, client_ip)

        with self._lock:
            q = self._hits[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                retry_after = max(1, int(window_seconds - (now - q[0])))
                return False, retry_after
            q.append(now)
            return True, 0


rate_limiter = SlidingWindowRateLimiter()


def get_client_ip() -> str:
    forwarded = request.headers.get('X-Forwarded-For', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.remote_addr or 'unknown'


def rate_limit(bucket: str, limit: int = 15, window_seconds: int = 60):
    """Decorator limiting endpoint hits per client IP within window_seconds."""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_app.config.get('RATE_LIMIT_ENABLED', True):
                return fn(*args, **kwargs)
            allowed, retry_after = rate_limiter.allow(bucket, get_client_ip(), limit, window_seconds)
            if not allowed:
                res = jsonify({
                    'error': f'Too many attempts. Please wait {retry_after}s and try again.',
                    'retry_after': retry_after,
                })
                res.status_code = 429
                res.headers['Retry-After'] = str(retry_after)
                return res
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def verify_same_origin_for_mutations():
    """Block cross-origin CSRF mutations when Origin or Referer mismatches host."""
    if request.method not in ('POST', 'PUT', 'PATCH', 'DELETE'):
        return None
    if not request.path.startswith('/api/'):
        return None

    origin = request.headers.get('Origin')
    referer = request.headers.get('Referer')
    allowed_hosts = {request.host.split(',')[0].strip()}
    fwd_host = request.headers.get('X-Forwarded-Host', '').split(',')[0].strip()
    if fwd_host:
        allowed_hosts.add(fwd_host)

    if origin:
        parsed = urlparse(origin)
        if parsed.netloc and parsed.netloc not in allowed_hosts:
            return jsonify({'error': 'Cross-origin request blocked'}), 403
    elif referer:
        parsed = urlparse(referer)
        if parsed.netloc and parsed.netloc not in allowed_hosts:
            return jsonify({'error': 'Cross-origin referer blocked'}), 403

    return None


def apply_security_headers(response):
    """Attach production security headers to every HTTP response."""
    if request.path.endswith('.js') and response.mimetype == 'text/plain':
        response.headers['Content-Type'] = 'application/javascript; charset=utf-8'
    elif request.path.endswith('.css') and response.mimetype == 'text/plain':
        response.headers['Content-Type'] = 'text/css; charset=utf-8'

    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault(
        'Permissions-Policy',
        'camera=(), microphone=(), geolocation=(), payment=()',
    )
    if request.is_secure:
        response.headers.setdefault(
            'Strict-Transport-Security',
            'max-age=31536000; includeSubDomains',
        )
    # Cache content-addressed assets & icons while forcing revalidation on unversioned JS/CSS/HTML
    if request.path.startswith('/api/imports/') and request.path.endswith('/file'):
        response.headers.setdefault('Cache-Control', 'private, max-age=300')
    elif request.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    elif request.path.startswith('/static/v/'):
        response.headers.setdefault('Cache-Control', 'public, max-age=31536000, immutable')
    elif request.path.startswith('/static/js/') or request.path.startswith('/static/css/'):
        response.headers['Cache-Control'] = 'public, max-age=0, must-revalidate'
    elif request.path.startswith('/static/') and not current_app.debug:
        response.headers.setdefault('Cache-Control', 'public, max-age=86400')
    return response
