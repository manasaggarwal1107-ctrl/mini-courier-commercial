# Engineering Transformation Changelog

## 2026-11-29 — Remediation wave (six acceptance findings) and full-system audit

- API keys fail closed: explicit, build-time-checked route authorization contract (`/leave` gap closed).
- CI: `POSTGRES_PORT`-aware PostgreSQL test guard; workflow sets 5432 (workflow still never executed on GitHub).
- Worker: read-only startup preflight (exit 3, nothing claimed); per-job statement/lock timeouts; over-budget jobs no longer failed after their side effects.
- Offline courier queue: 401 pauses and resumes after sign-in, bounded backoff, retryable conflicts; idempotency fingerprint independent of transport fields so lost responses are answered `duplicate`; mid-flight failures keep their original key, time and location.
- Subscriptions: no self-reactivation from suspended/past-due by choosing a plan; limit check on every change; lazy row-locked period rollover with re-check and audit.
- `.gitignore`: `*.dump`, `*.pem`, `*.key`.
- Audit fixes: webhook redirects refused (SSRF); nested JSON → 400; optional idempotency for shipment creation; migration `20261129_0011` (planner tenant FKs, global tracking-number check); 0008/0010 downgrade guards; Load planning empty state for new organizations; stale docs corrected; role walkthrough browser test.
- Tests: PostgreSQL 439/439 (restricted role); SQLite 412 + 27 skipped; frontend unit 24/24; browser 47/47. Nothing staged, committed, pushed or deployed.

## 2026-11-29 — Final wave (Phases 11–15): security, design system, AI, mobile & integrations, commercialization

- Takeover: Wave 2 claims re-verified (325/325 on PostgreSQL before changes); dev DB confirmed at `0008` connected as a superuser; Docker Desktop started.
- Phase 12: least-privilege runtime role (`scripts/db_roles.py`); migration `20261129_0009` PostgreSQL RLS + SECURITY DEFINER helpers; transaction-local tenant binding (`db/tenancy.py`); production refuses RLS-bypassing roles and incomplete configuration; JWT `kid` + key rotation; session list/revocation; verified-email invitations; uniform body cap; hardened headers; structured redacted logs with request ids; generic error bodies; S3-compatible storage adapter; worker graceful shutdown, stale-job reclaim, dead letter, heartbeat health; executed backup/restore drill; pip-audit and npm audit clean; threat model.
- Phase 11: design tokens and primitives (Dialog focus trap, Tabs, Drawer, DataTable, Tooltip, Skeleton, Breadcrumbs, ConnectionBanner), flattened visual style, accessible shell (skip link, page filter, mobile drawer, role-aware landing), route-level code splitting (initial JS 533 KB → 227 KB), axe tests, component/unit tests, Chromium/Firefox/WebKit + phone profiles.
- Phase 13: provider-independent AI boundary; rule-based ETA risk and exception triage; controlled analytics questions (no generated SQL); baseline forecasting; AI audit trail; human approval; reproducible synthetic evaluation (found 3 rule bugs, fixed).
- Phase 14: PWA (manifest, service worker that never caches API data); courier offline queue with idempotent batch sync, conflict handling and opt-in location; API keys; signed webhooks with retries, delivery log and SSRF guard; integration guide.
- Phase 15: migration `20261129_0010` (AI audit, API keys, webhooks, plans, subscriptions, usage, support grants, organization requests, billing events); entitlements and metering; trial/grace/suspension; sandbox billing webhook; organization and platform administration with audited support access; deployment and configuration docs; legal review list; CI updated (restricted role, audits, unit tests, 3 browsers).
- Tests: 392 backend on PostgreSQL as the restricted role (0 skipped); 371 + 21 skipped on SQLite; 16 frontend unit; 39 browser. CI still not executed; nothing committed, pushed or deployed.

## 2026-11-28 — Wave 2 (Phases 06–10): routing, delivery operations, customer portal, finance, analytics

- Takeover re-verification: Wave 1 225/225 on PostgreSQL; stale deployment/install/testing docs reconciled; roadmap waves renumbered after the owner merged Phases 06–10 into Wave 2.
- Migrations `20261128_0005` (depots, versioned dispatch route plans/routes/stops, dispatch stops, time windows, vehicle routing limits), `0006` (dispatch events, proofs of delivery, stored objects, exceptions, idempotency records, shared rate-limit buckets), `0007` (customers, portal accounts/invitations, background jobs, shipment ownership, `requested` status), `0008` (tax, zones, rate cards, pricing snapshots, invoices, credit notes, payments, allocations, refunds, history triggers). Head `20261128_0008`; local dev DB upgraded additively.
- Routing: heuristic multi-vehicle engine (Clarke-Wright, regret insertion, 2-opt, Or-opt, relocation; nearest-neighbour baseline) with capacity, pickup-delivery, time windows, route duration and vehicle limits; unroutable reasons; plan versioning/acceptance/comparison; reproducible benchmark.
- Delivery operations: assignment-scoped courier role and app (courier no longer sees all shipments), idempotent and ordered event ingestion with clock-skew handling, proof of delivery with object-storage abstraction, privacy-safe public tracking, live operations board, PostgreSQL-backed shared rate limiter.
- Customer portal: customer identity and invitations, separate portal authorization, shipment requests/approval/cancellation, tracking, invoices and payments, notification jobs and worker.
- Finance: configurable tax and rate cards, volumetric/chargeable weight, immutable pricing snapshots, gap-free numbering, invoices + PDF, credit notes, manual payments, allocations, refunds, gateway abstraction (no live gateway).
- Analytics: operational/financial/customer/fleet KPIs with documented formulas, organization-timezone periods with equal-elapsed comparison, CSV exports.
- Frontend: route optimisation workspace, live board, courier app, public tracking, customer portal, customers, billing, analytics; shipment/dispatch detail extensions.
- Testing: 325 backend tests (100 new) on PostgreSQL; Playwright browser suite in the repository (4 scenarios); CI workflow defined (not yet run).

## 2026-11-27 — Wave 1 (Phases 03–05): SaaS identity, tenancy, shipments, fleet, dispatch

- Takeover by Claude Code; Phase 02 independently re-verified on PostgreSQL (140/140) before any Wave 1 code.
- Migrations `20261127_0002` (identity, organizations, memberships, invitations, sessions, refresh/action tokens, audit log; tenant-scoped planning tables with legacy quarantine), `20261127_0003` (addresses, shipments, shipment parcels, append-only shipment events with PG trigger), `20261127_0004` (couriers, vehicles, dispatches, assignments with partial unique indexes). Head `20261127_0004`; local dev DB upgraded (it was empty).
- Authentication: Argon2id, cookie sessions (15-min JWT access + rotating refresh with reuse detection), CSRF + origin checks, rate limiting, password reset, email verification, logout/logout-all; SMTP optional and honest about non-delivery.
- Authorization: 7 roles × 21 permissions with escalation rules; platform admin via CLI only.
- Tenant isolation: membership-derived context, `TenantRepository`, org-bound `PlanningRepository`, composite foreign keys; legacy planner routes now require login + `X-Organization-Id`.
- Shipments: lifecycle state machine, tracking numbers, parcels in exact units, tracking events, search/filter/pagination, optimistic locking, bulk create.
- Fleet/dispatch: courier/vehicle management, availability, dispatch lifecycle, assignment with capacity checks, double-booking prevention proven under concurrency.
- Frontend: auth/onboarding/invitation screens, org switcher, shipments, shipment detail, couriers, vehicles, dispatch, organization admin; planner pages scoped per organization; authenticated downloads; security headers (CSP, frame denial).
- Scripts: `scripts/run-postgres-tests.ps1` + `pg_test_db.py` (disposable PG test DBs), `scripts/platform_admin.py` (grant/revoke platform admin, claim legacy workspace); `import_planner_json.py` now requires `--organization`.
- Dependencies: `argon2-cffi`, `PyJWT` (pinned). Tests: 225 pass on PostgreSQL 17; 220 + 5 PG-only skips on SQLite; tsc and production build pass; 28/28 live HTTP and 17/17 Edge browser checks.
- Nothing committed, pushed or deployed; no production or academic system accessed.

## 2026-11-27 — Phase 02 backend/database foundation

- Added SQLAlchemy 2 models, repository/service boundary, PostgreSQL engine/session lifecycle, current-schema readiness check, and explicit Alembic migration.
- Normal app no longer uses the singleton JSONB store or import-time JSON persistence; legacy JSON adapter remains for isolated existing tests.
- Added `/api/v1` compatibility aliases, PostgreSQL Compose config, ignored `.env` guidance, Python version selection, dev dependency group and pinned backend lock.
- Added explicit guarded legacy JSON importer and 10 database/importer tests; all 138 backend tests pass on Python 3.13.7.
- At the initial implementation baseline, PostgreSQL runtime/migration and Compose were unavailable; this status was superseded by the verification follow-up below. No production or academic system was touched.

## 2026-11-27 — Phase 02 PostgreSQL verification

- Verified the commercial Compose PostgreSQL 17 service as healthy at loopback port 55433. Corrected only the ignored local `.env` database URL target and credential component to match existing Compose settings; no secret values were printed or committed.
- Applied Alembic revision `20261127_0001` to the local development DB and inspected all 10 tables, indexes, constraints and foreign keys.
- Started the backend locally; liveness and DB-backed readiness both returned HTTP 200. Added opt-in PostgreSQL transaction/constraint/lifecycle integration tests.
- Full suite on Python 3.13.7: **140 passed, 1 warning in 8.22s**, including 2 PostgreSQL tests on a generated disposable database, which was removed after the run. SQLite migration tests remain separately included.
- Phase 02 tracker advanced to VERIFIED for its scoped foundation. No production/academic access, deployment, commit or push occurred.

## 2026-11-27 — Phase 01 audit foundation

- Added source-based architecture, security, testing, deployment, debt and roadmap documentation.
- Identified academic upstream issue; Phase 02 changed only local `main` tracking to commercial `origin/main` after confirming equal commits.
