# NOVA

NOVA is a personal AI assistant under development. The current deliverable is
the Phase 1 FastAPI backend foundation. The frontend directory is not yet a
deployed PWA.

## Architecture

The backend is a modular monolith built with FastAPI, SQLAlchemy, PostgreSQL,
and Alembic. Alembic manages schema changes; application startup checks that
PostgreSQL responds but never runs migrations automatically. Authentication,
login rate limiting, AI quota reservations, and usage records are stored in
PostgreSQL. Groq and Gemini are optional providers. NOVA starts in Degraded
Brain Mode when AI is unconfigured; local API functionality remains available.

## Local setup

1. Use Python 3.12 or newer and install the project and development dependencies
   with your preferred project workflow.
2. Create a PostgreSQL database and apply the checked-in Alembic migrations
   explicitly (`alembic upgrade head`).
3. Copy `.env.example` to `.env`. Set `DATABASE_URL` and generate a unique
   high-entropy `AUTH_RATE_LIMIT_HASH_KEY` of at least 32 characters.
4. Configure `ALLOWED_HOSTS` with the exact hostnames/IPs clients will use.
   The defaults permit localhost only. Configure `TRUSTED_PROXIES` only for
   known proxy addresses. CORS is empty by default; add exact origins only if
   a separate browser origin needs access. Same-origin PWA access needs no CORS
   entry. Wildcards are rejected.
5. Set the active provider API key and `AI_PROVIDER` if AI is wanted. Provider
   timeouts default to 60 seconds for Groq and 90 seconds for Gemini; each can
   be configured from 1 to 300 seconds. Automatic retries are disabled.
6. Start the API with `uvicorn backend.app.main:app`.

For Tailscale access, configure the actual `tailscale serve` hostname explicitly
in `ALLOWED_HOSTS`; add its HTTPS origin to `CORS_ORIGINS` only when the browser
uses a different origin from FastAPI. Add a proxy address to `TRUSTED_PROXIES`
only when that proxy is present in the deployment path. Do not use wildcard
hosts or origins.

## Health endpoints

- `GET /health` reports process liveness and does not depend on PostgreSQL or AI.
- `GET /api/v1/health/ready` reports database readiness, AI configuration,
  NOVA's local quota availability, and `provider_reachability: unknown`. It
  makes no paid provider call. AI unavailability does not make the process
  unhealthy.
- `GET /api/v1/health/database` checks the database directly.

Startup requires a successful PostgreSQL `SELECT 1` using the bounded
`DATABASE_CONNECT_TIMEOUT_SECONDS` (default 5, maximum 30). Schema changes
remain an explicit operator action.

## Login rate-limit maintenance

Expired login rate-limit records are deleted in one bounded transaction by the
one-shot command:

```powershell
python -m backend.app.maintenance cleanup-login-rate-limits
```

Use `--batch-size` to select a batch from 1 to 5000. Run it periodically from
an operator-controlled task if needed; NOVA does not create a background
scheduler.

## Tests

Run safe unit tests with `python -m pytest`. PostgreSQL integration tests and
`tests/test_migration_schema.py` can create tables/schema and delete test rows.
They require a separate disposable PostgreSQL database named with `test` and
both `TEST_DATABASE_URL` and the explicit opt-in
`NOVA_ALLOW_DESTRUCTIVE_TEST_DATABASE=1`. Never point these tests at a database
containing data you need. These database tests must be confirmed and run
separately from the safe unit suite.

## Roadmap

See [docs/MASTER_PLAN.md](docs/MASTER_PLAN.md). Phase 2 and later features have
not begun.
