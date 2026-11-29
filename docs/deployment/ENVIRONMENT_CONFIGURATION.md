# Environment and Production Configuration

Names and purpose only — never values. Production secrets belong in the host's secret store. `.env.example` lists every variable with empty/placeholder values.

**Fail-closed rule:** with `APP_ENV=production` the app refuses to start when any item marked *Required (prod)* is missing (`AppSettings.production_problems()`), when the runtime database role bypasses RLS, or when the schema revision is not current. `preview` logs the same gaps as warnings.

| Variable | Required (prod) | Purpose |
|---|---|---|
| `APP_ENV` | yes | `development`, `test`, `preview`, `production` |
| `COURIER_DATABASE_URL` | yes | `postgresql+psycopg://` URL of the **runtime role** (non-owner, NOBYPASSRLS). The generic `DATABASE_URL` is ignored on purpose. |
| `COURIER_MIGRATION_DATABASE_URL` | operator/CI only | Owner-role URL used by Alembic and `scripts/db_roles.py`; never given to the app |
| `COURIER_AUTH_SECRET` | yes | ≥32 chars; signs access tokens (with `kid`) and CSRF tokens |
| `COURIER_AUTH_SECRET_PREVIOUS` | during rotation | Comma-separated verification-only keys (see RUNBOOK "Rotate the signing key") |
| `COURIER_PUBLIC_BASE_URL` | yes (https) | Public origin; emailed links; Origin allow-list |
| `COURIER_TRUSTED_PROXY_HOPS` | set to the real number | Proxies that append to `X-Forwarded-For` (wrong value = spoofable client IPs) |
| `COURIER_RATE_LIMIT_BACKEND` | `database` | Shared PostgreSQL limiter (default outside tests) |
| `COURIER_SMTP_HOST`, `_PORT`, `_USERNAME`, `_PASSWORD`, `_SENDER`, `_TLS` | host yes | Transactional email |
| `COURIER_REQUIRE_VERIFIED_EMAIL` | default true in prod | Invitation acceptance requires a verified address |
| `COURIER_OBJECT_STORAGE` | `s3` | `local_dev` is refused outside development/test |
| `COURIER_OBJECT_STORAGE_ENDPOINT`, `_BUCKET`, `_REGION`, `_ACCESS_KEY_ID`, `_SECRET_ACCESS_KEY`, `_PATH_STYLE` | with s3 | Private bucket; https endpoint required |
| `COURIER_WEBHOOK_SIGNING_KEY` | yes | ≥32 chars; master key from which per-endpoint webhook secrets are derived |
| `COURIER_API_KEY_RATE_PER_MINUTE` | optional | Per-API-key limit (default 600) |
| `COURIER_TRIAL_DAYS`, `COURIER_PAST_DUE_GRACE_DAYS` | optional | Commercial policy (defaults 14 / 14) — owner decision |
| `COURIER_BILLING_SANDBOX_SECRET` | never in prod | Enables the **sandbox** billing webhook simulator; the sandbox endpoint is refused in production |
| `COURIER_AI_PROVIDER` | optional | `rules` (default). Any other value fails until a live provider is approved and implemented |
| `COURIER_LOG_FORMAT`, `COURIER_LOG_LEVEL` | optional | `json` (default) / `INFO` |
| `COURIER_WORKER_HEARTBEAT` | optional | Worker heartbeat file used by `run_worker.py --health` |
| `COURIER_TEST_RATE_LIMIT_MULTIPLIER` | must be unset | Browser-test convenience, honoured only when `APP_ENV=test`; production check rejects it |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_PORT` | local only | Docker Compose development database |

Database pool: 5 connections + 5 overflow per process, `pool_pre_ping`, 30-minute recycle (`backend/app/db/engine.py`). Size the managed database's connection limit for (instances × 10) + worker + migrations, or put a transaction-mode pooler in front (transaction-local `set_config` is compatible with transaction pooling).

Health checks: liveness `GET /api/v1/health/live`; readiness `GET /api/v1/health/ready` (database reachable and schema current); worker `python scripts/run_worker.py --health` (heartbeat age, stale jobs); operator metrics `GET /api/v1/platform/metrics` (platform admins only).

Retention (owner decision, not yet configured): sessions/tokens, audit events, AI audit records, webhook delivery attempts, proof photos and coordinates, usage records, backups.
