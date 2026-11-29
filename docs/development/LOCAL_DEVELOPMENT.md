# Local Development

## Supported runtime and dependencies

Python support is `>=3.12,<3.15`; `.python-version` selects Python 3.12. Python 3.12 is preferred. If the launcher is available:

```powershell
py -3.12 -m venv .venv
```

Install the exact runtime lock with `.\.venv\Scripts\python.exe -m pip install -r backend\requirements-runtime.lock`. For test/development dependencies use `backend\requirements.lock` (resolved full environment) or intentionally resolve updated versions with `backend\requirements-dev.txt`, review changes, rerun tests, and refresh the lock. Runtime constraints are in `pyproject.toml`; test additions are in `backend/requirements-dev.txt` and the optional `dev` extra. This audit environment had Python 3.13.7, not 3.12; all tests ran under 3.13.7.

## PostgreSQL with Docker Compose

The local Compose service was verified on PostgreSQL 17 at loopback port 55433. Configure:

1. Copy `.env.example` to `.env`; replace the local placeholder password and set `COURIER_DATABASE_URL` to the same local credentials/database, host `127.0.0.1` and port `55433` (or the selected `POSTGRES_PORT`). URL-encode special characters in credentials.
2. Start the DB: `docker compose up -d postgres`.
3. Load local variables into the current PowerShell session without printing them: `. .\scripts\load-dev-env.ps1`.
4. Apply migrations from repository root: `Push-Location backend; ..\.venv\Scripts\python.exe -m alembic upgrade head; Pop-Location`.
5. Verify migration: `Push-Location backend; ..\.venv\Scripts\python.exe -m alembic current; Pop-Location`.
6. Start the backend from `backend/`: `..\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000`. Verified in this environment on port 8017; `/api/v1/health/live` and `/api/v1/health/ready` both returned HTTP 200 with PostgreSQL available.

### First use of the app (Wave 1)

1. Optionally set `COURIER_AUTH_SECRET` in `.env` (generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"`). Without it, development uses an ephemeral key and everyone is signed out when the server restarts.
2. Build the UI once (`cd frontend; npm install; npm run build`) and open `http://127.0.0.1:8000/`.
3. Choose **Create an account**, enter a company name, and you become the owner of a new organization. Invite teammates from **Organization → Members**; without SMTP the app shows a one-time invitation link to share.
4. The planner (Route planning menu) is per organization. **Reset** loads the demo network and parcels into the current organization only.

Email is not delivered unless `COURIER_SMTP_*` is configured; password reset and verification then report "not configured" rather than pretending to send.

Operator-only actions (not available over HTTP):

- `..\.venv\Scripts\python.exe ..\scripts\platform_admin.py grant-admin --email you@example.com`
- `..\.venv\Scripts\python.exe ..\scripts\platform_admin.py claim-legacy --owner-email you@example.com --name "Company"` (only if migration 0002 quarantined pre-existing Phase 02 data)

Importing legacy planner JSON into one organization: `..\.venv\Scripts\python.exe ..\scripts\import_planner_json.py --organization <org-slug> --source ..\sample_data\road_network.json` (then `parcels_24.json`). The importer is append-only, repeat-safe and refuses non-local or non-dev/test databases.

The service binds only to loopback and persists in a named Docker volume. Credentials are required through `.env`; Compose does not embed a default password.

## Without Docker

Install PostgreSQL locally using the platform’s package/installer, create an empty development database and a least-privilege local user, then set `COURIER_DATABASE_URL` to a `postgresql+psycopg://` connection. Do not reuse production or academic credentials. The app refuses SQLite outside `APP_ENV=test` and requires an explicit current migration before startup.

## Tests

From repository root: `\.venv\Scripts\python.exe -m pytest backend\tests -q --basetemp=backend\.pytest-temp`. The default suite uses temporary JSON stores and disposable SQLite files. To run the opt-in PostgreSQL checks, set both `COURIER_DATABASE_URL` and `COURIER_TEST_DATABASE_URL` only within the test process to a dedicated disposable local DB named `mini_courier_phase02_test_*` at the configured local Compose port. Never point tests at production.


## Wave 2 additions

- **Environment**: optional `COURIER_RATE_LIMIT_BACKEND` (`database` default outside tests, `memory`), `COURIER_TRUSTED_PROXY_HOPS`, `COURIER_OBJECT_STORAGE` (`local_dev` default in development/test, refused in preview/production; `none`), `COURIER_OBJECT_STORAGE_DIR` (default `backend/.local-object-store`, git-ignored). See `.env.example`.
- **Background worker** (customer status notifications): `.venv\Scripts\python.exe scripts\run_worker.py --once` (or `--interval 10`). Without SMTP jobs finish as `skipped / email_not_configured`.
- **Routing benchmark**: `.venv\Scripts\python.exe scriptsenchmark_routing.py` (writes `docs/benchmarks/routing_results.*`).
- **Browser tests**: `powershell -File scripts\run-e2e.ps1` (disposable PostgreSQL DB, installed Edge). Details: `CI_AND_BROWSER_TESTING.md`.
- **Getting started with the new features**: add a depot (Route optimisation → Depots) with trusted coordinates, give shipment addresses coordinates, create a dispatch with courier + vehicle, run an optimisation, accept it, move the dispatch to *assigned*; link a courier login on the courier record (`user_id`) so that person sees "My runs". For billing, add a tax rate and a rate card, create a customer, book shipments for it, then create and issue an invoice. Invite customer portal users from the customer page.

## Final wave additions (Phases 11-15)

- **Database roles / RLS:** migrations run as the owner role; to run the app under RLS locally create a runtime role (`python scripts/db_roles.py create --role courier_app --password-env COURIER_APP_DB_PASSWORD`), point `COURIER_DATABASE_URL` at it, keep the owner URL in `COURIER_MIGRATION_DATABASE_URL`, and re-run `python scripts/db_roles.py grant --role courier_app` after each migration. `python scripts/db_roles.py check` reports whether RLS is enforced. With the superuser URL the app still runs in development but logs a warning.
- **Frontend:** `npm run test:unit` (node:test, no extra deps); `npm run build` writes code-split chunks and `bundle-report.json`; the service worker registers only on https/localhost and never caches `/api/`.
- **Browsers:** `npx playwright install chromium firefox webkit`, then `powershell -File scripts\run-e2e.ps1` (all projects) or `... --project=chromium`.
- **Worker:** `scripts/run_worker.py --interval 10` (Ctrl+C stops gracefully); `--health` reads the heartbeat.
- **Tools:** `scripts/evaluate_ai.py`, `scripts/backup_restore_drill.py --workdir <scratch>`, `python -m pip_audit -r backend/requirements.lock` (pip-audit is installed in the local venv as a dev tool; it is not a runtime dependency).
- Platform admin flag: `python scripts/platform_admin.py ...` (unchanged); the admin screen is `#/platform`.
