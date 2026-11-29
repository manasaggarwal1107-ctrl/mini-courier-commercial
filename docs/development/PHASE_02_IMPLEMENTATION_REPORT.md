# Phase 02 Implementation Report

Date: 2026-11-27. No production or academic system was accessed, modified, migrated, or deployed.

## Repository and Git safety

- Root is `C:/Users/User/mini-courier-commercial`; current branch `main`.
- `origin` is the commercial GitHub URL; `academic-original` is preserved as the separate academic URL.
- Local `HEAD`, `origin/main`, and `academic-original/main` were exactly the same commit `3809db0d51cae17f367c1389249b0d1756ad68ea` before the operation.
- Local `main` upstream is now `origin/main`. This changed only local Git configuration; no merge/rebase/reset/push or history rewrite occurred.
- Initial status contained Phase 01 documentation created in the prior turn as untracked files. Those audit documents were preserved and updated where requested. Application source files were otherwise clean before implementation.

## Implementation

- Added Python environment configuration in `backend/app/core/settings.py`; production/test/dev URLs are explicit `COURIER_DATABASE_URL` values. Generic `DATABASE_URL` is ignored to avoid accidental inheritance. Secret URL values are omitted from configuration repr and health responses.
- Added SQLAlchemy 2 engine/session lifecycle helpers in `backend/app/db/engine.py`. Connection pools are bounded; sessions are method-scoped; transaction contexts commit/rollback/close. Startup checks connectivity and exact Alembic revision; shutdown disposes the engine. No startup migration/schema creation/sample seed occurs.
- Added declarative models in `backend/app/db/models.py` and migration `backend/migrations/versions/20261127_0001_planning_foundation.py`: locations, roads, parcels, planner settings, optimization runs, route plans, route stops, normalized route-stop parcel assignments, benchmark runs. Constraints/indexes cover uniqueness, status/ranges, endpoint FKs and operational filters. Declared value stays integer whole currency units to preserve knapsack semantics.
- Added `PlanningRepository` and `PlannerService`. Existing API workflows persist relational data; planning input reads share one DB transaction snapshot. The existing algorithm layer remains ORM-independent. Optimization JSON is retained for response compatibility while core run/route/assignment data is normalized.
- Removed singleton JSONB behavior and file fallback from the normal app. Explicit `create_app(data_dir=...)` and legacy Store remain only for existing isolated compatibility tests.
- Added compatible `/api/v1` aliases for every old API route plus live/ready health endpoints and a bounded status-filtered parcel pagination endpoint. The existing frontend may continue using `/api`.
- Added `docker-compose.yml` for local PostgreSQL 17 with a named volume, localhost-only port mapping and health check. Docker was unavailable, so it was not started or validated. `.env.example` contains placeholders and `.gitignore` keeps secret-bearing `.env*` files ignored.
- Added `.python-version` (3.12 preferred), runtime/dev dependency grouping, and pinned runtime/test locks (`backend/requirements-runtime.lock`, `backend/requirements.lock`). Python 3.12 was not installed locally; tests ran on supported Python 3.13.7.
- Added `scripts/import_planner_json.py`: requires an explicit source, validates data, appends only, skips existing location/road/parcel codes, reports discovered/inserted/skipped/rejected, and refuses remote/production/academic-like targets. It never runs on startup and was not run against PostgreSQL.
- Updated `start.ps1` to choose supported Python 3.12–3.14 and load local `.env` without printing values; added pinned `run-tests.ps1` behavior.

## API and algorithm compatibility

No old endpoint was removed; aliases share handlers and shapes. Existing algorithms and benchmark/learning/report services were preserved. The planner now caps persisted parcel reads/imports at 10,000 records until pagination is implemented. Route result payloads remain compatible; route stops and parcel assignment rows are also normalized.

## Verification

- Initial run: **138 passed** on Python 3.13.7; the SQLite-only scope of that run is superseded by the PostgreSQL follow-up below.

### PostgreSQL verification follow-up — 2026-11-27

- Compose verification: `docker compose ps` reported `mini-courier-commercial-postgres-1` as `Up (healthy)`, image `postgres:17-alpine`, published only at `127.0.0.1:55433`.
- Safe local configuration check found the ignored `.env` URL initially targeted `localhost:5432` and its password component did not match the Compose `POSTGRES_PASSWORD`. Updated only the local `COURIER_DATABASE_URL` host, port and password component; preserved username/database and did not print credentials. Confirmed scheme `postgresql+psycopg`, target `127.0.0.1:55433`, and user/database/password agreement with local Compose settings. `.env` remains ignored and is not tracked.
- Migration command, from `backend/`: `..\\.venv\\Scripts\\python.exe -m alembic upgrade head`; completed successfully against the local development DB. `..\\.venv\\Scripts\\python.exe -m alembic current` returned `20261127_0001 (head)`.
- PostgreSQL catalog inspection found all 10 expected tables: `alembic_version`, `locations`, `roads`, `parcels`, `planner_settings`, `optimization_runs`, `route_plans`, `route_stops`, `route_stop_parcels`, `benchmark_runs`. Verified declared indexes, unique constraints, range/status checks and foreign keys, including road endpoints, parcel destination, depot, route/run/stop and parcel-assignment relationships.
- Started the documented backend command on loopback using Python 3.13.7: `python -m uvicorn app.main:app --host 127.0.0.1 --port 8017`. `/api/v1/health/live` returned `200 {status: live}`; `/api/v1/health/ready` returned `200 {status: ready, database: available}` against the migrated local PostgreSQL database.
- Added opt-in `backend/tests/test_postgresql_integration.py`. It rejects non-loopback targets, requires a generated `mini_courier_phase02_test_*` database on the configured Compose port, and tests PostgreSQL commit/rollback, uniqueness/check constraints and application lifespan/readiness.
- Created a separate randomly named disposable PostgreSQL test database, migrated it, ran the full backend suite with the opt-in PostgreSQL tests, then dropped only that generated test DB. Command: `.venv\\Scripts\\python.exe -m pytest backend/tests --basetemp=backend/.pytest-temp -v` with `COURIER_DATABASE_URL` and `COURIER_TEST_DATABASE_URL` set in-process to that DB and `APP_ENV=test`. Result: **140 passed, 1 warning in 8.22s** (42 algorithm, 21 API, 10 database foundation, 17 feasibility regression, 48 pipeline, 2 PostgreSQL integration).
- The SQLite migration upgrade/downgrade test still runs as part of the suite and passed. SQLite and PostgreSQL evidence are separately identified; PostgreSQL 17 migration and integration are now verified locally.
- The warning remains Starlette TestClient's deprecation notice recommending `httpx2`. Python 3.12 was not installed; all checks used supported Python 3.13.7. No frontend build, production DB, Vercel deployment or academic system was accessed.

## Security and deployment

Authentication/authorization and tenant enforcement remain absent; `/api` and `/api/v1` are still global and unauthenticated. Versioning is compatibility only, not a security control. Do not use for customer data. A future deployment of this code requires PostgreSQL configuration and applied migration `20261127_0001`; old `/tmp` persistence is no longer the normal store. No production env or deployment was changed.

## Phase status and next steps

Phase 02 is **VERIFIED** for the scoped backend/database foundation after the local PostgreSQL 17 migration, schema inspection, DB-backed application checks and 140-test suite passed. This does not verify production persistence or tenant isolation. Phase 03 still requires owner-approved tenant semantics. The schema does not contain fake organizations; current parcel/location uniqueness is explicitly single-workspace and must become organization-scoped in Phase 03.
