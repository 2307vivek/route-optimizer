#!/bin/sh
set -eu

python - <<'PY'
import os
import time

import psycopg
import redis

timeout = int(os.getenv("WAIT_FOR_SERVICES_SECONDS", "60"))
deadline = time.time() + timeout

db_kwargs = {
    "dbname": os.getenv("DB_NAME", "route_optimizer"),
    "user": os.getenv("DB_USER", "route_optimizer"),
    "password": os.getenv("DB_PASSWORD", "route_optimizer"),
    "host": os.getenv("DB_HOST", "db"),
    "port": os.getenv("DB_PORT", "5432"),
    "connect_timeout": 2,
}
redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")

while True:
    errors = []
    try:
        with psycopg.connect(**db_kwargs) as conn:
            conn.execute("SELECT 1")
    except Exception as exc:  # noqa: BLE001 - startup probe should retry on any transient error
        errors.append(f"db: {exc}")

    try:
        client = redis.Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        client.ping()
        client.close()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"redis: {exc}")

    if not errors:
        print("PostgreSQL and Redis are ready.")
        break
    if time.time() >= deadline:
        raise SystemExit("Timed out waiting for services: " + " | ".join(errors))
    print("Waiting for services... " + " | ".join(errors))
    time.sleep(2)
PY

python manage.py migrate --noinput

if [ "${SKIP_STATION_IMPORT:-0}" != "1" ]; then
  python manage.py import_stations
else
  echo "SKIP_STATION_IMPORT=1; skipping station import."
fi

exec "$@"
