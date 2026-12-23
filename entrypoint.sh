#!/bin/sh
set -e

echo "Waiting for PostgreSQL..."
python - <<'EOF'
import os
import sys
import time
import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.db import connections
from django.db.utils import OperationalError

deadline = time.time() + int(os.environ.get("DB_WAIT_TIMEOUT", "60"))
while True:
    try:
        with connections["default"].cursor() as cursor:
            cursor.execute("SELECT 1")
        break
    except OperationalError as exc:
        if time.time() >= deadline:
            print(f"PostgreSQL did not become ready in time: {exc}", file=sys.stderr)
            sys.exit(1)
        time.sleep(1)
print("PostgreSQL is ready.")
EOF

echo "Waiting for Redis..."
python - <<'EOF'
import os
import sys
import time
import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.conf import settings
import redis

redis_url = getattr(settings, "REDIS_URL", "")
if not redis_url:
    print("REDIS_URL not configured; skipping Redis wait.")
    sys.exit(0)

deadline = time.time() + int(os.environ.get("REDIS_WAIT_TIMEOUT", "60"))
while True:
    try:
        client = redis.from_url(redis_url, socket_connect_timeout=3, socket_timeout=3)
        if client.ping():
            client.close()
            break
    except Exception as exc:
        if time.time() >= deadline:
            print(f"Redis did not become ready in time: {exc}", file=sys.stderr)
            sys.exit(1)
        time.sleep(1)
print("Redis is ready.")
EOF

echo "Running database migrations..."
python manage.py migrate --noinput

echo "Collecting static files..."
python manage.py collectstatic --noinput

echo "Ensuring configured superuser exists..."
python manage.py ensure_superuser

echo "Starting ASGI server..."
exec "$@"
