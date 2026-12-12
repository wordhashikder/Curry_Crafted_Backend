#!/bin/sh
# Starts the Curry Crafted API on every (re)deploy:
#   1. wait for the database,
#   2. bring the schema and the stored catalogue data up to date (Alembic migrations),
#   3. add anything missing from the seed (insert-only),
#   4. start the web server.
#
# Migrations are the only thing that changes existing rows, and each one is recorded in the alembic_version table.
# A redeploy applies only the migrations that have not run yet. When there are none ("already at head") the
# database is not touched at all, so customer, order and product data stay exactly as they are.
# If a migration fails, PostgreSQL rolls it back, the container stops, and the previous data stays intact.
set -e

if [ "${RUN_MIGRATIONS:-true}" = "true" ]; then
  python -m app.scripts.wait_for_db

  echo "[entrypoint] database revision before: $(alembic current 2>/dev/null | grep -o '^[0-9A-Za-z_]*' | tail -n 1 || true)"
  echo "[entrypoint] latest revision in this build: $(alembic heads 2>/dev/null | grep -o '^[0-9A-Za-z_]*' | tail -n 1 || true)"
  alembic upgrade head
  echo "[entrypoint] database revision now: $(alembic current 2>/dev/null | grep -o '^[0-9A-Za-z_]*' | tail -n 1 || true)"
else
  echo "[entrypoint] RUN_MIGRATIONS=false: skipping database migrations"
fi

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
