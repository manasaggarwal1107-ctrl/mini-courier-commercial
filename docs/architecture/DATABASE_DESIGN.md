# Database Design

PostgreSQL 17 is the authoritative store (SQLite only for isolated tests). SQLAlchemy 2 mappings: `backend/app/db/models.py` (planning), `db/identity.py`, `db/operations.py`; shared helpers in `db/base.py`. Alembic head: **`20261129_0011`** (Wave 2 tables in `db/routing.py`, `db/tracking.py`, `db/customers.py`, `db/finance.py`). Startup requires exactly this revision; migrations are never run automatically.

## Conventions

- UUID primary keys (`planner_settings` keyed by `organization_id`). `created_at`/`updated_at` timestamptz on mutable tables.
- Every tenant-owned table has `organization_id NOT NULL → organizations.id ON DELETE RESTRICT` (organizations are suspended/archived, never cascaded away).
- Tenant tables expose `UNIQUE (organization_id, id)` so children reference parents with **composite foreign keys** `(organization_id, parent_id)`, making cross-tenant links impossible.
- Enumerations are `VARCHAR` + named `CHECK` constraints (portable, easy to extend by migration).
- Money: `BIGINT` minor units + `currency CHAR(3)`; planner declared value stays whole-unit integer for knapsack compatibility. Weight: grams `INTEGER`; dimensions: millimetres `INTEGER`; coordinates `NUMERIC(9,6)` with range and both-or-neither checks. No binary floating point for money or measures.
- Optimistic locking `version INTEGER` on shipments, couriers, vehicles, dispatches.

## Identity and tenancy (revision 0002)

| Table | Key constraints |
|---|---|
| `organizations` | unique `slug` (3–63), status ∈ active/suspended/archived/legacy_quarantine, contact, country, timezone, `settings` JSON (validated keys only) |
| `users` | unique lower-cased `email` (`CHECK email = lower(email)`), Argon2id `password_hash`, status, `email_verified_at`, `last_login_at`, `password_changed_at`, `is_platform_admin` |
| `organization_memberships` | unique `(organization_id, user_id)`; role ∈ 7 roles; status active/revoked; invited/revoked by + timestamps (supports multiple orgs per user and re-invitation) |
| `organization_invitations` | token SHA-256 unique, email, role, expiry, accepted/revoked |
| `auth_sessions` | user, expiry, last seen, revoked + reason, user agent, IP |
| `auth_refresh_tokens` | session FK cascade, unique token hash, used_at (rotation/reuse detection) |
| `auth_action_tokens` | purpose ∈ password_reset/email_verification, unique hash, expiry, used_at |
| `audit_events` | append-only; org, actor, action, target, details JSON (no secrets), IP |

## Planning tables (Phase 02, tenant-scoped in 0002)

`locations` (unique `(organization_id, name)`, `(organization_id, id)`), `roads` (composite FKs to both endpoints in the same org), `parcels` (unique `(organization_id, parcel_code)`, index `(organization_id, status, deadline)`), `planner_settings` (PK `organization_id`), `optimization_runs` / `benchmark_runs` (index `(organization_id, is_current, created_at)`), `route_plans` → `route_stops` → `route_stop_parcels` (scoped through their run). Algorithms are unchanged; only data access is organization-bound.

## Shipments (revision 0003)

| Table | Notes |
|---|---|
| `addresses` | reusable address with optional verified coordinates; owned per org |
| `shipments` | globally unique `tracking_number`; composite FKs to sender/recipient addresses; status (11 values), service type, priority, declared value, expected/actual pickup & delivery, cancellation, creator, version. Indexes `(org, status, created_at)`, `(org, created_at)`, `(org, reference)`, `(org, expected_delivery_at)` |
| `shipment_parcels` | composite FK → shipment (cascade), unique `(shipment_id, sequence)`, package type, grams, mm, fragile, handling, declared value |
| `shipment_events` | append-only status/tracking history: type, from/to status, occurred vs recorded time, location text/coords, description, actor, source (user/system/courier/integration), details. PostgreSQL trigger `courier_append_only()` blocks UPDATE/DELETE (also on `audit_events`) |

## Fleet and dispatch (revision 0004)

| Table | Notes |
|---|---|
| `couriers` | optional `user_id` (partial unique per org), employment type/status, availability (5 values) |
| `vehicles` | unique `(organization_id, registration_number)` (upper-case check), type, `capacity_value NUMERIC(10,3) > 0` + unit kg/m3/parcels, status, availability |
| `dispatches` | unique `(organization_id, reference)`; composite FKs to courier and vehicle; `CHECK` courier+vehicle required in assigned/ready/in_progress; partial unique indexes `uq_dispatches_active_courier` / `_vehicle` over reserving statuses |
| `dispatch_assignments` | composite FKs to dispatch and shipment; status active/removed/completed with who/when/why; partial unique `uq_dispatch_assignments_active_shipment` (one active assignment per shipment); `sequence` reserved for Wave 2 stop ordering |

## Legacy data and reversibility

Migration 0002 assigns any pre-existing Phase 02 planning rows to a single member-less `legacy_quarantine` organization (claim with `scripts/platform_admin.py claim-legacy`). All Wave 1 migrations downgrade cleanly; 0002's downgrade refuses if planning data spans more than one organization. Verified on SQLite and PostgreSQL by `backend/tests/test_migrations_wave1.py`.

## Deferred

Branches, customer accounts (Wave 3), invoices (Wave 3), route stop table linked to `dispatch_assignments.sequence` (Wave 2), retention policies for sessions/audit/events.


## Wave 2 tables (revisions 0005–0008)

All carry `organization_id`, `UNIQUE (organization_id, id)` where referenced, and composite foreign keys to their tenant parents.

| Revision | Table | Notes |
|---|---|---|
| 0005 | `depots` | trusted coordinates required; unique name per org |
| 0005 | `dispatch_route_plans` | numbered optimisation run; options, inputs, metrics, baseline, comparison, warnings, unroutable list, dispatch version snapshot; immutable except decision fields (trigger) |
| 0005 | `dispatch_route_plan_routes` | one per dispatch in a run; partial unique index: one `accepted` route per dispatch; only `status` may change |
| 0005 | `dispatch_route_plan_stops` | scheduled stops (planned times, wait, service, leg, window, load); append-only |
| 0005 | `dispatch_stops` | operational stops with actual arrival/departure; partial unique (dispatch, sequence) for live stops and (shipment, type) for open stops |
| 0005 | `shipments` +4 columns, `vehicles` +6 columns | pickup/delivery windows (checked end >= start); speed, max route minutes, parcel weight/length limits, volume and parcel capacities |
| 0006 | `dispatch_events` | append-only run/stop timeline (device + receipt time, location, source, idempotency key) |
| 0006 | `shipment_events` +2 columns | `dispatch_id`, `dispatch_stop_id` (composite FKs) |
| 0006 | `stored_objects`, `delivery_proofs` | file metadata (no binaries) and proof of delivery (one per shipment); immutable |
| 0006 | `operational_exceptions` | open/resolved exceptions linked to shipment/dispatch/stop |
| 0006 | `idempotency_records` | unique (user, scope, key); stored response |
| 0006 | `rate_limit_buckets` | (key hash, window) fixed-window counters; not tenant data |
| 0007 | `customers`, `customer_accounts`, `customer_invitations` | portal identity (unique user per org; token hash only) |
| 0007 | `shipments` +4 columns, status `requested` | `customer_id` (composite FK), `origin`, cancellation request fields |
| 0007 | `background_jobs` | durable queue; unique (org, type, dedupe key); attempts, last error |
| 0008 | `tax_rates`, `tax_rate_components`, `pricing_zones`, `pricing_zone_rules`, `rate_cards` | pricing configuration (rates in basis points) |
| 0008 | `shipment_charges` | pricing snapshot; one live charge per shipment (partial unique); only status/invoice/void change |
| 0008 | `document_sequences` | (org, series, year) counters |
| 0008 | `invoices`, `invoice_lines`, `invoice_line_taxes` | CHECK `balance = total - paid - credited >= 0`; issued invoices/lines immutable (triggers) |
| 0008 | `credit_notes`, `payments`, `payment_allocations`, `refunds` | integer minor units + currency; history-preserving triggers |

PostgreSQL trigger functions: `courier_append_only()` (Wave 1), `courier_guard_immutable(mutable columns...)`, `courier_invoice_guard(...)`, `courier_invoice_child_guard()`.

The legacy planner's own `route_plans`/`route_stops` tables (graph-node parcels) are unchanged and intentionally separate from the dispatch route tables.

Row-level security: see the Phase 12 section below.


## Phase 12-15 (revisions 0009-0010)

| Revision | Object | Notes |
|---|---|---|
| 0009 | RLS + policy `tenant_isolation` on 39 tenant tables and 3 planner child tables | `organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid`; not FORCEd (owner bypasses) |
| 0009 | `courier_tracking_organization(text)`, `courier_claim_jobs(int, int)`, `courier_job_health()` | SECURITY DEFINER, `search_path` pinned, EXECUTE revoked from PUBLIC |
| 0010 | `ai_audit_records` | feature, requester, input refs (ids), provider/model version, output, confidence, data quality, recommended action, approval, decider, final action |
| 0010 | `api_keys` | SHA-256 digest (unique), display prefix, scopes, creator, expiry, last use, revocation |
| 0010 | `webhook_endpoints`, `webhook_deliveries` | URL, events, active, secret generation (secret derived, not stored); one row per delivery attempt; composite FK |
| 0010 | `plans` (global), `subscriptions` (one per org), `usage_records`, `billing_events` (global) | 5 concept plans seeded (NULL prices, `draft`); usage unique per (org, metric, dedupe key) |
| 0010 | `support_access_grants`, `organization_requests` | time-limited support access; data-export / closure requests |
| 0010 | `background_jobs.job_type` += `webhook_delivery` | |
| 0010 | `courier_api_key_lookup(text)`, `courier_platform_org_summary()` | SECURITY DEFINER; ids/aggregates only |

All 8 new tenant tables have RLS. Both revisions downgrade cleanly (exercised on SQLite and PostgreSQL by `test_migrations_wave2.py`, which upgrades to head and downgrades through 0010 → 0004). Runtime privileges are granted by `scripts/db_roles.py grant` (not by migrations, because role names are environment-specific).

## Revision 0011 — planner tenant foreign keys

The earlier claim "composite tenant FKs on every tenant table" was not true for two planner columns: `parcels.destination_location_id` and `planner_settings.depot_location_id` referenced `locations(id)` only. `20261129_0011` adds `(organization_id, <col>) → locations(organization_id, id) ON DELETE SET NULL (<col>)` on PostgreSQL (the column-list form clears only the reference, never `organization_id`), after verifying that no cross-tenant reference exists (it refuses otherwise and changes nothing). The original single-column FKs remain (same delete behaviour) and the ORM models still declare only those, because SQLite — used solely for isolated tests — cannot express the column-list form; autogenerate will therefore report these two PostgreSQL-only constraints as unknown and must not drop them. `roads` already had composite FKs (plus redundant single-column ones, left in place). Every other tenant-to-tenant FK includes `organization_id` (verified against the live catalog).
