# Wave 2 Implementation Report — Phases 06–10

Date: 2026-11-28. Executor: Claude Code. Scope: route optimisation, delivery operations and tracking, customer portal, finance and billing, analytics. Nothing was committed, pushed or deployed. No academic or production system was accessed.

Detail lives in the phase documents: `docs/architecture/ROUTING_ENGINE.md`, `REALTIME_EVENTS.md`, `CUSTOMER_PORTAL.md`, `FINANCIAL_MODEL.md`, `ANALYTICS_DEFINITIONS.md`, `docs/development/CI_AND_BROWSER_TESTING.md`.

## 1. Takeover audit and Wave 1 verification

* Repository: branch `main` tracking commercial `origin/main` at `3809db0`; Wave 1 work uncommitted (76 paths at start) and preserved. Remotes unchanged (`academic-original` still configured — never pushed to).
* PostgreSQL container healthy on 127.0.0.1:55433; dev DB at `20261127_0004`.
* Wave 1 gate re-run before any change: `scripts\run-postgres-tests.ps1` → **225 passed** on a fresh disposable database.
* Documentation reconciliation: the HANDOFF itself was consistent; the stale "no authentication / tenant isolation / Docker absent / migration 0001" claims were in `docs/deployment/PRODUCTION_READINESS.md`, `DEPLOYMENT_ARCHITECTURE.md`, `ENVIRONMENT_CONFIGURATION.md`, `docs/INSTALL_AND_RUN.md` and `docs/TESTING.md`. They were corrected with a short history kept. The roadmap wave table now reflects the owner's merge of the old Waves 2 and 3 into this Wave 2 (later waves renumbered, phase numbers unchanged).

## 2. Results by phase

| Phase | Status | Evidence |
|---|---|---|
| 06 Route optimisation | **VERIFIED (Wave 2 scope)** | 23 engine unit tests + 14 API tests (2 PostgreSQL-only: concurrent acceptance, immutability), reproducible benchmark, browser scenario 2 |
| 07 Delivery operations & tracking | **VERIFIED (Wave 2 scope)** | 14 tests (concurrent duplicate/conflicting actions on PostgreSQL), browser scenario 3 |
| 08 Customer portal | **VERIFIED (Wave 2 scope)** | 10 tests, browser scenario 4 |
| 09 Finance & billing | **VERIFIED (Wave 2 scope)** | 7 calculator unit tests + 14 API tests (concurrent numbering, immutability triggers on PostgreSQL), browser scenario 4 |
| 10 Analytics & BI | **VERIFIED (Wave 2 scope)** | 7 period unit tests + 7 API tests |
| Cross-phase workflows A–D | **VERIFIED** | `test_end_to_end.py` (2) and the browser suite |

"VERIFIED (Wave 2 scope)" means the master prompt's Part 15 criteria passed with executed evidence; exclusions are listed in §21–22.

### Phase 06 — route optimisation
Dispatch-based planning (real assignments + optional unassigned shipments), multi-vehicle heuristic engine (Clarke-Wright savings, regret insertion, 2-opt, Or-opt, relocation; nearest-neighbour baseline), weight/volume/parcel capacity, pickup-before-delivery, hard time windows, service times, max route duration, vehicle restrictions, courier availability, priority-weighted objective, explicit unroutable list with reasons, versioned immutable plans, accept/reject/compare/re-optimise, operational `dispatch_stops`, depots. Shipments get pickup/delivery windows; vehicles get speed, max route minutes, parcel size limits and secondary capacities. No geocoding, no invented coordinates, distances labelled estimated.

### Phase 07 — delivery operations
Assignment-scoped courier API and app (fixes the Wave 1 "couriers see all shipments" limitation), idempotent actions, ordered offline sync, clock-skew correction, late-event back-fill, failed-attempt tracking with exceptions, return to depot, proof of delivery with object-storage abstraction (local dev backend only), privacy-safe rate-limited public tracking, live operations board (polling), shared PostgreSQL rate limiter, trusted-proxy client IP.

### Phase 08 — customer portal
Customers, portal accounts and invitations, separate portal authorization context without staff permissions, shipment requests with approval, cancellation and cancellation requests, privacy-safe tracking and delivery confirmation, invoices and payment history, account settings, notification preferences, durable tenant-scoped notification jobs and worker.

### Phase 09 — finance
Tax rates with components, zones, rate cards (customer/zone precedence), volumetric and chargeable weight, immutable pricing snapshots, gap-free invoice and credit-note numbering, invoices from real charges, PDF, credit notes, void, manual payments with allocations, overpayments, refunds, payment void, payment-gateway abstraction and webhook verifier without any live gateway, PostgreSQL history triggers.

### Phase 10 — analytics
Operational, financial, customer and fleet KPIs with formulas, organization-timezone periods, equal-elapsed previous-period comparison, null-safe ratios, per-currency money, dashboards with real data, six CSV exports with permission checks and formula-injection protection.

## 7. Architecture changes

Still one modular monolith. New layers: `app/routing/` (pure engine + distance/geocoding providers), `app/core/storage.py` (object storage), `app/api/idempotency.py`, `app/payments.py` (gateway contract), `app/domain/pricing.py` and `periods.py` (pure), services `routing`, `route_state`, `courier_ops`, `public_tracking`, `live_ops`, `customers`, `portal`, `finance`, `jobs`, `analytics`. `Result` gained raw (binary/CSV) bodies and headers; `Services` gained `storage`; limiter is pluggable. New permissions: `courier.operate`, `customers.view`, `customers.manage`. The courier role lost `shipments.view`, `shipments.track` and `dispatch.view` (intentional security change; the Wave 1 RBAC test was updated accordingly). `Permissions-Policy` now allows same-origin geolocation (courier location capture) and CSP allows `blob:` images (proof photos).

## 8. Database and migrations

| Revision | Content |
|---|---|
| `20261128_0005` | depots; dispatch route plans/routes/stops; dispatch stops; shipment time windows; vehicle routing limits; `courier_guard_immutable()` |
| `20261128_0006` | dispatch events, delivery proofs, stored objects, operational exceptions, idempotency records, rate-limit buckets; dispatch/stop context on shipment events |
| `20261128_0007` | customers, customer accounts, customer invitations, background jobs; shipment `customer_id`, `origin`, cancellation request; `requested` status |
| `20261128_0008` | tax rates/components, zones, rate cards, shipment charges, document sequences, invoices/lines/line taxes, credit notes, payments, allocations, refunds; invoice guard triggers |

All additive with no backfill; every tenant table has `organization_id`, `UNIQUE (organization_id, id)` and composite FKs; check constraints on existing tables use batch mode for SQLite. Downgrade of 0007 refuses while `requested` statuses exist. Tested upgrade → downgrade → upgrade on SQLite and on a disposable PostgreSQL database (`test_migrations_wave2.py`), and the Wave 1 chain test still downgrades through all four. Head: **`20261128_0008`**. The local dev DB was upgraded from 0004 to 0008 (additive; no reset, no volume change).

## 9. Routing algorithms and benchmark
See `ROUTING_ENGINE.md`. Executed benchmark (`docs/benchmarks/routing_results.md`): on 12 synthetic seeded instances (20–150 jobs) the better improved construction was 8.7 %–30.7 % shorter than nearest-neighbour and assigned more shipments on 5 instances. Heuristic; no optimality claim.

## 10–13. Events, portal, finance, KPIs
See `REALTIME_EVENTS.md`, `CUSTOMER_PORTAL.md`, `FINANCIAL_MODEL.md` (worked example: 2.5 kg fragile express parcel → ₹145.00 + CGST ₹13.05 + SGST ₹13.05 = ₹171.10), `ANALYTICS_DEFINITIONS.md`.

## 14. API endpoints
136 routes under `/api/v1` (61 in Wave 1). New groups: depots, route plans, dispatch route/reoptimise/timeline, courier (`/courier/me|dispatches|actions|sync|proof-files`), shipment proof and charges, operations live/exceptions, public tracking, customers, portal (`/api/v1/portal/...`), tax rates, pricing zones, rate cards, pricing quote, uninvoiced charges, invoices (+issue/void/credit notes/PDF), payments (+allocations/void/refunds), payment webhook placeholder, analytics (operations/finance/customers/fleet), exports. Full table: `docs/architecture/API_ARCHITECTURE.md`.

## 15. Frontend screens
Route optimisation (plans and history, new run, plan detail with KPIs, baseline comparison, coordinate plot, per-vehicle stop tables, unroutable list, compare, accept/reject, depots), dispatch route section and run timeline, live operations board, courier "My runs" (mobile-friendly stop cards, pickup/delivery/failed/skip/issue, proof modal with photo, return to depot), public tracking page, customer portal shell (overview, shipments, request, detail/tracking, invoices + PDF, payments, account), customers (list, create, detail, portal invitations, revoke, suspend), billing (invoices, create from charges, detail with issue/void/credit note/payment, payments with refund/void, pricing & tax configuration), shipment detail panels (customer, pricing snapshot, proof of delivery), analytics (operations, finance, customers, fleet, exports). Existing Wave 1 and planner screens preserved. No design-system rewrite.

## 16. Security review
* Tenant isolation re-inspected; all new tables use composite FKs and `TenantRepository`; cross-tenant tests for routes, dispatches, timelines, tracking events, customers, invoices, payments, allocations, analytics, exports, portal and background jobs (`test_end_to_end.py::test_workflow_d…`, per-phase isolation tests).
* **RLS deferred** (documented decision): the application connects as the database owner (the Compose superuser locally), which bypasses RLS, and no separate least-privilege application role exists yet. Enabling RLS correctly needs that role, a per-transaction `SET LOCAL` tenant setting in `framework.endpoint`, policies on ~50 tables and tests run as the application role — otherwise it would give false assurance. Compensating controls: membership-derived context, scoped repositories, composite FKs, append-only/immutability triggers, cross-tenant tests for every resource.
* Shared rate limiting via PostgreSQL (login, reset, registration, public tracking, portal requests, invitation acceptance, courier actions, proof uploads, route runs, exports).
* Idempotency for courier actions and payments; replay protection; uploads restricted by magic bytes, size and purpose.
* Audit events: route plan created/accepted/rejected, route invalidated, dispatch changes, courier actions, exceptions resolved, shipment priced, invoice drafted/issued/voided/deleted, credit notes, payments recorded/allocated/voided/refunded, customer and portal changes, exports.
* Privacy: public tracking whitelist; courier stop view minimal; portal hides internal notes and dispatch data.
See `SECURITY_AUDIT.md` for open findings.

## 17–19. Test results (executed 2026-11-28)

| Gate | Result |
|---|---|
| PostgreSQL 17 (`scripts\run-postgres-tests.ps1`, JUnit) | **325 tests: 325 passed, 0 failed, 0 errors, 0 skipped**, 82.9 s, exit 0 |
| SQLite (`pytest backend/tests`, JUnit) | **325 collected: 314 passed, 11 skipped (PostgreSQL-only), 0 failed**, 57.2 s, exit 0 |
| `npm run typecheck` | pass |
| `npm run build` | pass (`app.js` 519 KB, `app.css` 49 KB) |
| Playwright (`scripts\run-e2e.ps1`, Edge 158, disposable PostgreSQL) | **4 passed** (14.1 s) |

New Wave 2 tests: 100 (routing engine 23, route planning 14, delivery operations 14, customer portal 10, pricing 7, finance 14, periods 7, analytics 7, end-to-end 2, migrations 2). The 107 algorithm/pipeline/legacy tests are unchanged.

Real defects found by the gates and fixed: concurrent first invoice of a year raced on creating the numbering row (PostgreSQL only — fixed with `INSERT … ON CONFLICT DO NOTHING` + row lock); our own Permissions-Policy blocked courier geolocation and the CSP blocked proof photos (found by the browser tests).

## 20. CI status
`.github/workflows/ci.yml` added (PostgreSQL service, Alembic, PostgreSQL + SQLite suites, type check, build, Playwright with Chromium). **Not executed** — nothing was pushed.

## 21. Known limitations
Heuristic routing with estimated straight-line distances, single depot per run, one active dispatch per courier/vehicle; no geocoding provider; local-dev object storage only; SMTP untested against a real server; notifications only for status transitions; polling (no push); customer self-registration is invitation-only; no currency conversion; no payment gateway; tax configuration not legally reviewed; analytics computed on demand (no pre-aggregation) and daily buckets in Python; exports CSV only (no XLSX); RLS not enabled; CI not run; browser tests cover one browser (Edge); frontend bundle 519 KB unsplit.

## 22. Remaining technical debt
See `TECHNICAL_DEBT.md` (updated).

## 23. Git status
115 changed paths (30 modified, 85 untracked), nothing committed or pushed. See HANDOFF for the file summary.

## 24. Separation
No production database, Vercel project, deployment, academic repository, academic deployment or academic database was read or modified. Only the local Compose PostgreSQL server was used (dev DB migrated additively; tests used disposable `mini_courier_test_*` databases that were dropped).

## 25. Next wave
See HANDOFF §"Next execution wave".
