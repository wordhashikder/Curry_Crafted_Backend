# Curry Crafted API (backend)

The single backend for Curry Crafted: FastAPI + PostgreSQL (SQLAlchemy 2 async, Alembic migrations), managed with **uv**.
The storefront (`../frontend`) and the admin dashboard (`../dashboard`) have no API routes, server actions or database
code of their own: every read and write goes through this API.

```
Curry_Crafted/
├── backend/     ← this app (FastAPI, port 8000)
├── dashboard/   ← admin dashboard (Next.js, port 3001 in development)
└── frontend/    ← storefront (Next.js, port 3000)
```

## Run it locally (Windows, macOS or Linux)

Needs [uv](https://docs.astral.sh/uv/) and PostgreSQL 15 or newer. The quickest PostgreSQL is Docker:

```bash
docker run -d --name currycraft-db -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=currycraft -p 5432:5432 postgres:17
```

Then:

```bash
cd backend
copy .env.example .env           # macOS/Linux: cp .env.example .env   (then fill in the values)
uv sync                          # Python 3.13 + locked dependencies from uv.lock
uv run alembic upgrade head      # creates the tables
uv run python -m app.seed        # catalogue, settings, first Super Admin, demo customer (safe to repeat)
uv run uvicorn app.main:app --reload --port 8000
```

- Health: http://localhost:8000/api/v1/health
- Interactive API docs (Swagger, with an **Authorize** button): http://localhost:8000/api/docs. Off in production unless `API_DOCS_ENABLED=true`.

Then start the two Next.js apps with `API_INTERNAL_URL=http://localhost:8000` and the same `INTERNAL_API_KEY`
(see their READMEs).

## Environment variables

In `.env` (local) or Coolify's Environment Variables (production). `.env` is gitignored and never copied into the Docker
image. The full list with comments is in `.env.example`.

| Variable | What it is |
| --- | --- |
| `DATABASE_URL` | PostgreSQL URL (`postgres://`, `postgresql://` or `postgresql+asyncpg://`) |
| `APP_ENV` | `production` (default in Docker) or `development` |
| `ALLOWED_ORIGINS` | Extra browser origins allowed to send changes (same-origin requests are always allowed) |
| `INTERNAL_API_KEY` | Shared secret, same value on all three apps. Server-side page renders send it so they aren't rate-limited per visitor |
| `CLOUDINARY_URL`, `CLOUDINARY_FOLDER` | Media uploads (folder `curry-crafted`) |
| `SEED_SUPERADMIN_EMAIL`, `SEED_SUPERADMIN_PASSWORD`, `SEED_SUPERADMIN_NAME` | First Super Admin, created once by the seed; must choose a new password at first sign-in |
| `SEED_DEMO_DATA`, `SEED_DEMO_CUSTOMER_PASSWORD` | Demo customer `demo@currycrafted.test` with sample orders, plans, group orders and notifications |

## API

Everything is under `/api/v1`. Browsers never call the backend directly: each Next.js app forwards its own `/api/*` to
`/api/v1/*` here (same domain, so cookies stay first-party and httpOnly). Response shapes, cookies and messages are
identical to the old built-in Node.js backend.

| Area | Endpoints (under `/api/v1`) |
| --- | --- |
| Public | `GET health`, `session`, `config`, `settings`, `catalog/products`, `catalog/bundles`, `delivery/restrictions`, `search`, `schedule` · `POST/DELETE postcode` · `POST cart/quote`, `forms/{kind}` |
| Authentication (every role) | `POST auth/login` (one login: the role is detected from the credentials), `auth/token` (OAuth2 form, Bearer token), `auth/refresh`, `auth/logout`, `auth/logout-all`, `auth/change-password`, `auth/forgot-password`, `auth/reset-password` · `GET auth/me`, `auth/sessions` · `DELETE auth/sessions/{id}` |
| Customer registration | `POST auth/register` |
| Checkout and orders | `POST checkout`, `checkout/pay` · `GET orders/{reference}` · `POST orders/{reference}/reorder` |
| Account | `GET/POST account/addresses` · `POST account/details`, `password`, `preferences` · `GET account/orders`, `rewards` · `GET account/plans`, `POST account/plans/{id}` · `GET account/reviews`, `POST account/reviews/{reference}` · `GET account/notifications`, `POST account/notifications/read` · `GET/POST account/order-updates` · `GET account/group-orders` |
| Admin | `GET/PUT admin/settings/frozen-range` · `GET admin/dashboard` · `GET/POST admin/media` |

## Authentication

One endpoint signs everyone in: `POST /auth/login {email, password}`. The API looks the email up among customers and
staff, checks the password, and signs the matching account in, so the caller never says which role it is. The response
has `principal` (`kind`, `role`, `capabilities`, `portal`) plus the older `user` (customers) / `staff` keys.

- `audience` (`storefront` | `dashboard`, optional): which website is asking. An account that belongs to the other
  website is refused with `403 {code: "wrong_portal", portal}` and no session is created. It also breaks a tie if the
  same email and password exist as both a customer and a staff account.
- Sessions are opaque tokens kept hashed on the server. Browsers get an httpOnly cookie. API tools and mobile apps send
  `Authorization: Bearer <token>`; get the token from `POST /auth/token` (OAuth2 password form, used by Swagger's
  Authorize button) or from `/auth/login` with `"client": "api"`. `POST /auth/refresh` rotates it.
- `/auth/forgot-password` always answers the same; `/auth/reset-password` takes the emailed single-use token (60 minutes),
  signs out every session and, for staff, clears a lockout. Needs the SMTP settings and `PUBLIC_SITE_URL` / `DASHBOARD_URL`.
- The old `/admin/auth/*` routes remain as hidden aliases for the dashboard build already deployed.

## Security

- Passwords: Argon2id (customers and staff). Sessions: random tokens, only their SHA-256 is stored; httpOnly cookies,
  `Secure` behind https.
- Staff: 5 failed sign-ins lock the account for 15 minutes; one generic error message; 8-hour sessions; changing the
  password signs out other sessions; the first Super Admin must change the seeded password before anything else works.
  Role permissions are checked by the API (Frozen switch and media: Super Admin).
- Same-origin check on every change, JSON-only bodies, rate limits on sign-in, password, promo and payment endpoints,
  request ids and JSON logs, no stack traces in responses, API docs off in production.
- Rate limits are kept in memory, so run **one** instance with `WEB_CONCURRENCY=1`.

## Catalogue photos on Cloudinary (one-off)

```bash
uv run python -m app.scripts.upload_catalogue_images --source ../frontend/public
```

Uploads every product, bundle and plan photo unchanged to `curry-crafted/catalogue/…`, downloads each one back to check
the bytes are identical (SHA-256), records it in the media library and writes `app/seed/data/cloudinary-images.json`
(public URLs only, no secrets). Commit that file and redeploy: the seed then points the live database at the Cloudinary
copies. Safe to run again. Pictures that are part of the site design stay in the storefront's `public/` folder.

## Tests and checks

```bash
uv run ruff check . && uv run ruff format --check .
TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgres uv run pytest -q
```

Tests create and drop their own `currycraft_test` database. `tests/contract/` replays 196 storefront requests and, with
`CONTRACT_BASELINE` set, compares every response with the previous Node.js backend.

## Docker / Coolify

`Dockerfile` + `docker-entrypoint.sh`: on every start it waits for the database, runs `alembic upgrade head`, the
idempotent seed (`RUN_SEED=true`), then uvicorn on port 8000 with `--proxy-headers`. Health check: `/api/v1/health`.

**Redeploys update the database automatically.** Each migration in `alembic/versions` runs once and is recorded in the
`alembic_version` table. A redeploy applies only the migrations that have not run yet; when there are none the
database is left exactly as it is. Two containers starting together take turns (a PostgreSQL advisory lock), and a
failed migration is rolled back and stops the start, so the previous data stays intact. The image build fails if two
migrations branch from the same parent. To change existing rows (the seed only adds missing ones), add a new
migration that updates only the rows that still differ, as `20261212_0008` does. Settings: `RUN_MIGRATIONS` (default
true), `DB_WAIT_SECONDS` (default 60).
See `COOLIFY-SETUP.md` in the delivery folder for the step-by-step setup.
