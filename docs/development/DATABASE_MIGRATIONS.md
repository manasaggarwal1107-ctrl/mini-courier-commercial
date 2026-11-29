# Database Migrations

Alembic configuration is `backend/alembic.ini`; scripts are `backend/migrations/`. Migration execution is an explicit operator action. The application never runs upgrades automatically.

1. Set `APP_ENV=development` and `COURIER_DATABASE_URL` for a local disposable PostgreSQL database.
2. From repository root run `Push-Location backend; ..\.venv\Scripts\python.exe -m alembic current; Pop-Location` to inspect the database revision.
3. Review pending scripts, then explicitly run `Push-Location backend; ..\.venv\Scripts\python.exe -m alembic upgrade head; Pop-Location`.
4. Verify with `alembic current` and run the repository/database tests.

Revisions: `20261127_0001` planning foundation → `20261127_0002` identity, tenancy and tenant-scoped planning → `20261127_0003` shipments → `20261127_0004` fleet and dispatch (**head**). Normal application startup/readiness require exactly the head revision.

Wave 1 data safety: 0002 moves any pre-existing planning rows into one member-less `legacy_quarantine` organization (never deleted, never given to a customer; claim with `scripts/platform_admin.py claim-legacy`). Downgrading 0002 refuses when planning data spans more than one organization. Downgrading 0003/0004 drops shipment/fleet tables and is only for disposable databases. Verified on SQLite and PostgreSQL by `backend/tests/test_migrations_wave1.py`; the local dev database (empty) was upgraded to `20261127_0004` on 2026-11-27. When adding a migration, update `CURRENT_SCHEMA_REVISION` in `backend/app/db/engine.py` alongside the migration and tests.

Verification record (2026-11-27): `alembic upgrade head` and `alembic current` succeeded against the local PostgreSQL 17 Compose database; current revision was then `20261127_0001 (head)` (Phase 02). The schema catalog was inspected. Wave 1 (same day): dev DB upgraded to `20261127_0004 (head)`; every suite run migrates a fresh disposable PostgreSQL database from base to head. A separately generated PostgreSQL test database was also migrated and removed after integration tests. SQLite upgrade/downgrade verification remains separate.

Do not run downgrade on production or a database with valuable data. `alembic downgrade base` drops the whole schema and is used only by the disposable SQLite migration test. Back up and review all schema/data migrations before any future production action. This phase did not connect or migrate production or academic databases.


## Wave 2 revisions (2026-11-28)

| Revision | Adds | Downgrade |
|---|---|---|
| `20261128_0005` | depots, `dispatch_route_plans`, `dispatch_route_plan_routes`, `dispatch_route_plan_stops`, `dispatch_stops`; shipment pickup/delivery windows; vehicle routing limits; `courier_guard_immutable()` trigger function | drops them (route history is lost; development only) |
| `20261128_0006` | `dispatch_events`, `delivery_proofs`, `stored_objects`, `operational_exceptions`, `idempotency_records`, `rate_limit_buckets`; `shipment_events.dispatch_id/dispatch_stop_id` | drops them |
| `20261128_0007` | `customers`, `customer_accounts`, `customer_invitations`, `background_jobs`; shipment `customer_id`, `origin`, cancellation request; `requested` status | **refuses** while any shipment/event uses `requested` |
| `20261128_0008` | finance tables and invoice/charge/payment guard triggers | **refuses** while invoices, payments, credit notes, refunds, allocations or charges exist; drops the empty tables otherwise |
| `20261129_0009` | PostgreSQL RLS + policy `tenant_isolation` on 42 tables; SECURITY DEFINER helpers for tracking lookup and the job queue | disables RLS, drops policies/functions (no data touched) |
| `20261129_0010` | AI audit, API keys, webhooks + deliveries, plans (seeded concepts), subscriptions, usage, support grants, organization requests, billing events; RLS on the 8 tenant tables; `webhook_delivery` job type | **refuses** while any of those tables holds records; otherwise drops them |
| `20261129_0011` | composite tenant FKs `parcels(organization_id, destination_location_id)` and `planner_settings(organization_id, depot_location_id)` → `locations(organization_id, id)` with `ON DELETE SET NULL (<col>)`; `courier_tracking_number_exists(text)` | drops them (no data touched). **Upgrade refuses** if any cross-tenant reference already exists |

Current head: **`20261129_0011`** (`CURRENT_SCHEMA_REVISION` in `backend/app/db/engine.py`). All revisions are additive with no backfill; refused downgrades roll back as a whole (Alembic runs a multi-step downgrade in one PostgreSQL transaction). Check constraints added to existing tables use `batch_alter_table` so SQLite rebuilds the table; PostgreSQL alters in place. Migration drafts were generated with `alembic revision --autogenerate` against a disposable database at the previous head and then hand-reviewed (portable defaults, triggers, batch mode, safety checks). Verified by `test_migrations_wave2.py` (upgrade from 0004 with Wave 1 data → head → refused lossy downgrade → downgrade to 0004 → upgrade) on SQLite and PostgreSQL, by `test_migrations_wave1.py` downgrading through all revisions, and by `test_migrations_final.py` (0011 refusal on pre-existing cross-tenant references, FK enforcement and delete semantics, downgrade guards, SQLite no-op chain).

Apply to the local dev DB: `. .\scripts\load-dev-env.ps1; Push-Location backend; ..\.venv\Scripts\python.exe -m alembic upgrade head; Pop-Location`. Never run migrations automatically at startup or against a production database without an approved release procedure.
