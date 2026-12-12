# Curry Crafted API (FastAPI): production image for Coolify (or any Docker host).
# uv installs the locked dependencies; the app runs as a non-root user on port 8000.
#
# Every redeploy starts through docker-entrypoint.sh, which waits for the database and runs `alembic upgrade head`:
# migrations that have not run yet are applied (schema AND data corrections), and when there are none the database
# is left exactly as it is. Set RUN_MIGRATIONS=false to skip that step, RUN_SEED=false to skip the insert-only seed.

# ---------- 1. Build: install locked dependencies into /app/.venv ----------
FROM python:3.13-slim-bookworm AS builder
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PYTHON=/usr/local/bin/python3.13
RUN pip install --no-cache-dir uv==0.11.32
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-install-project
COPY . .
RUN uv sync --locked --no-dev
# Fail the build, not the deploy, if two migrations branch from the same parent (alembic would refuse to upgrade).
# This reads the migration files only; it needs no database.
RUN test "$(/app/.venv/bin/alembic heads | grep -c '(head)')" = "1" || (echo "ERROR: the migrations have more than one head" >&2; exit 1)

# ---------- 2. Run ----------
FROM python:3.13-slim-bookworm AS runner
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    APP_ENV=production \
    PORT=8000 \
    RUN_MIGRATIONS=true \
    RUN_SEED=true
RUN groupadd --system app && useradd --system --gid app --home /app app
WORKDIR /app
COPY --from=builder --chown=app:app /app /app
RUN chmod +x /app/docker-entrypoint.sh
USER app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os,urllib.request,sys; sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/api/v1/health', timeout=4).status == 200 else 1)"

ENTRYPOINT ["/app/docker-entrypoint.sh"]
