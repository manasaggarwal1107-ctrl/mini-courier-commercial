# Backend Architecture

## Runtime and startup

`backend/app/main.py:create_app` builds Starlette routes and reads `AppSettings`; it does not connect, create schema, seed data, or write files during import. Starlette lifespan calls `verify_database` (connectivity plus exact Alembic revision) before serving and disposes the engine pool on shutdown. Missing/invalid `COURIER_DATABASE_URL`, connectivity failures, or an unapplied migration fail startup without including the URL in the diagnostic. No migrations run automatically. `create_app(data_dir=...)` is an explicit JSON compatibility mode for existing isolated tests only.

## Layers

- HTTP handlers, response mapping and `/api` + `/api/v1` route registration: `main.py`.
- Request validation: Pydantic classes in `models.py` and the `body()` helper.
- Application persistence boundary: `services/planner.py` (`PlannerService`).
- SQL queries and transactions: `repositories/planning.py` (`PlanningRepository`).
- Engine/session/base/ORM: `db/{engine,base,models}.py`.
- Explicit migrations: `backend/migrations/` and `alembic.ini`.
- Pure algorithms and domain orchestration: `algorithms/` and `services/pipeline.py`.
- Reports, benchmark, learning, datasets and exports remain separate services.

Each repository method owns its session. Writes use `sessionmaker.begin()` so commit, rollback and close are managed. Optimization inputs load in one read transaction; computation runs outside a database lock, and the result carries a snapshot signature so later requests can mark it stale. Run, route, stops and parcel-stop links persist atomically. The normal app uses a bounded SQLAlchemy pool with pre-ping/recycle. The legacy JSON Store has no PostgreSQL mode and is only selected by explicit `data_dir` in tests.

## Validation, exceptions, and logging

Pydantic validates inputs; the existing `ApiError`, validation, algorithm and unexpected exception handlers remain. Unexpected errors return a safe message. Structured logging, request correlation IDs, metrics/tracing, rate limiting and audit logs remain future work. Database health responses do not expose connection details.

## Runtime and deployment notes

`pyproject.toml` retains Python `>=3.12,<3.15` and Vercel entrypoint metadata. No production configuration was read or changed. Any deployment of this code requires an explicitly configured `COURIER_DATABASE_URL` and migration revision `20261127_0001`; the old `/tmp` file setting is no longer the normal persistence source. Do not deploy until PostgreSQL migrations/runtime are verified and the public unauthenticated API risk is addressed.
