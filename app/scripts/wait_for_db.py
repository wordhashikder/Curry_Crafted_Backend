"""Wait until PostgreSQL accepts connections (used by docker-entrypoint.sh before migrations run).

    python -m app.scripts.wait_for_db            # up to DB_WAIT_SECONDS (default 60), exit 1 if it never answers

On a redeploy the database container can still be starting or restarting when the API container comes up. Without
this wait the migration step would fail on the first refused connection and the deploy would crash-loop.
"""

import asyncio
import os
import sys
import time

from sqlalchemy import text

from app.core.database import dispose_engine, session_factory


async def _ping() -> None:
    try:
        async with session_factory()() as s:
            await s.execute(text("SELECT 1"))
    finally:
        await dispose_engine()


def main() -> int:
    deadline = time.monotonic() + float(os.environ.get("DB_WAIT_SECONDS", "60"))
    attempt = 0
    while True:
        attempt += 1
        try:
            asyncio.run(_ping())
            print(f"[entrypoint] database is reachable (attempt {attempt})", flush=True)
            return 0
        except Exception as exc:  # noqa: BLE001 - any connection error: keep waiting until the deadline
            if time.monotonic() >= deadline:
                print(f"[entrypoint] database is not reachable: {exc.__class__.__name__}: {exc}", file=sys.stderr, flush=True)
                return 1
            print(f"[entrypoint] waiting for the database (attempt {attempt}): {exc.__class__.__name__}", flush=True)
            time.sleep(2)


if __name__ == "__main__":
    sys.exit(main())
