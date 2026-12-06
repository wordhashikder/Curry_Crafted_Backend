#!/bin/sh
# Starts the Curry Crafted API: database migrations, idempotent seed, then the web server.
set -e

echo "[entrypoint] applying database migrations"
alembic upgrade head

if [ "${RUN_SEED:-true}" = "true" ]; then
  echo "[entrypoint] seeding (safe to repeat: only adds what is missing)"
  python -m app.seed
fi

# --proxy-headers: trust X-Forwarded-* from Coolify's proxy for client IPs and https detection.
exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port "${PORT:-8000}" \
  --workers "${WEB_CONCURRENCY:-1}" \
  --proxy-headers \
  --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-*}" \
  --no-server-header
