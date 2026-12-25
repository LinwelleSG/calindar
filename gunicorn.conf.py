import os

bind = f"0.0.0.0:{os.environ.get('PORT', '5000')}"
# Single worker with multiple threads preserves Socket.IO in-memory rooms & presence
# while handling concurrent HTTP + WebSocket connections cleanly.
workers = 1
worker_class = 'gthread'
threads = int(os.environ.get('GUNICORN_THREADS', '8'))
timeout = 120
keepalive = 5
accesslog = '-'
errorlog = '-'
loglevel = os.environ.get('LOG_LEVEL', 'info')
