# Wave 1 Implementation Report — Phases 03, 04, 05

Date: 2026-11-27. Executed by Claude Code (takeover from Codex). Working tree only: nothing was committed, pushed or deployed. No production database, Vercel setting, academic repository or academic deployment was accessed.

## 1. Executive summary

Wave 1 turns the single-workspace planner into a multi-tenant logistics SaaS foundation:

- **Phase 03 (identity and access):** organizations, users, memberships, invitations, 7 organization roles plus a CLI-only platform-admin flag, a 21-permission RBAC matrix, Argon2id passwords, cookie sessions with short-lived signed access tokens and rotating refresh tokens (with reuse detection), CSRF and origin protection, rate limiting, password reset and email verification, an audit log, and tenant isolation enforced in the request pipeline, the repositories and the database.
- **Phase 04 (shipments):** shipments, addresses, multi-parcel shipments with exact units, an 11-state lifecycle with permission-aware transitions, append-only tracking history (immutable at database level on PostgreSQL), search/filter/pagination, optimistic locking, and all-or-nothing bulk creation.
- **Phase 05 (fleet and dispatch):** couriers (optional login link), vehicles (capacity in kg, m³ or parcels), availability management, a 7-state dispatch lifecycle, shipment assignment with capacity checks, and double-booking prevention in three layers (row locks, service rules, partial unique indexes), proven with concurrent threads on PostgreSQL.
- **Frontend:** real screens for login/registration/recovery/invitations/onboarding, organization switching, shipments, shipment detail, parcels, tracking, couriers, vehicles, dispatch and organization administration. The existing planner screens now run inside the selected organization.
- **Existing algorithms** (Merge Sort, 0/1 Knapsack, Dijkstra, Nearest Neighbour TSP, route heuristic) are untouched; all 107 algorithm/feasibility/pipeline tests still pass.

Evidence: **225 backend tests pass on PostgreSQL 17** (0 skipped), 220 pass + 5 PostgreSQL-only skips on SQLite, TypeScript type check and production build pass, **28/28 live HTTP checks** and **17/17 real-browser (Microsoft Edge) UI checks** pass against the running server with zero browser runtime errors.

## 2. Original repository condition (takeover audit)

- Branch `main` tracking `origin/main` (commercial); `academic-original` remote also configured (not used). HEAD `3809db0`.
- Phase 02 work uncommitted: 14 modified files and 20 untracked paths (all preserved; nothing reset, cleaned or reverted).
- Backend: Starlette + Pydantic + SQLAlchemy 2 + Alembic + psycopg 3; one migration `20261127_0001`; no auth, no tenancy; every `/api` and `/api/v1` route global and anonymous.
- Frontend: React 19 + TypeScript + Tailwind 4, esbuild; `node_modules` absent (installed during this wave).

## 3. Phase 02 verification gate — independently re-verified

| Check | Result |
|---|---|
| Compose `postgres` (postgres:17-alpine) | Up (healthy), `127.0.0.1:55433->5432` |
| Real app configuration (`.env`, values not printed) | `postgresql+psycopg`, `127.0.0.1`, `55433` |
| `alembic current` on dev DB | `20261127_0001 (head)` |
| App `/api/v1/health/live` and `/ready` via real config | 200 / `{"status":"ready","database":"available"}` |
| Full suite on a freshly generated, migrated, disposable PG DB | 140 tests passed (dropped afterwards) |
| Dev DB contents | All 9 planning tables empty (no historical data to backfill) |

Result: **Phase 02 VERIFIED**; Wave 1 proceeded.

## 4. Architecture changes

Modular monolith, same process, new boundaries:

```
backend/app/
  api/framework.py   request pipeline: origin+CSRF -> authenticate -> tenant (membership) -> permission -> 1 transaction
  api/routes.py      the /api/v1 route table (auth mode, tenant flag, permission per endpoint)
  core/permissions.py  roles, permissions, role->permission matrix, escalation rules
  core/security.py   Argon2id, JWT access tokens, opaque token hashing, CSRF binding, rate limiter
  core/settings.py   env config (auth secret, SMTP, public URL); secrets never in repr
  domain/lifecycle.py  shipment & dispatch state machines, tracking numbers, unit conversion (pure)
  db/base.py | models.py (planning) | identity.py | operations.py
  repositories/tenant.py   org-scoped data access (no unscoped get-by-id exists)
  repositories/planning.py now bound to one organization
  schemas/identity.py | operations.py   extra="forbid" request models (anti mass-assignment)
  services/identity.py organizations.py shipments.py fleet.py dispatch.py email.py
```

Handlers contain no business logic: `routes.py` maps HTTP to service functions; services own rules and transactions use the per-request unit of work. The legacy planner endpoints keep their paths and response shapes but now resolve an organization-scoped `PlannerService` per request (`X-Organization-Id`, verified against the caller's membership). The `create_app(data_dir=...)` JSON adapter remains only for the unchanged legacy API regression tests and is unreachable from the normal app.

## 5. Database models introduced or changed

New (16 tables): `organizations`, `users`, `organization_memberships`, `organization_invitations`, `auth_sessions`, `auth_refresh_tokens`, `auth_action_tokens`, `audit_events`, `addresses`, `shipments`, `shipment_parcels`, `shipment_events`, `couriers`, `vehicles`, `dispatches`, `dispatch_assignments`.

Changed (planning): `organization_id NOT NULL` + FK (RESTRICT) on `locations`, `roads`, `parcels`, `optimization_runs`, `benchmark_runs`; `planner_settings` primary key changed from the `'default'` singleton to `organization_id`; uniqueness moved to `(organization_id, name)` and `(organization_id, parcel_code)`; composite `(organization_id, location_id)` FKs on road endpoints. Details: `docs/architecture/DATABASE_DESIGN.md`.

## 6. Migration revisions

| Revision | Content |
|---|---|
| `20261127_0002` | identity/tenancy tables; tenant-scope planning tables; legacy quarantine; `planner_settings` re-keyed (copy-then-swap) |
| `20261127_0003` | addresses, shipments, shipment parcels, shipment events; PostgreSQL append-only trigger on `shipment_events` and `audit_events` |
| `20261127_0004` | couriers, vehicles, dispatches, dispatch assignments; partial unique indexes against double-booking |

Head: **`20261127_0004`** (`CURRENT_SCHEMA_REVISION` updated). Legacy data strategy: if Phase 02 rows exist, they are moved into one new `legacy_quarantine` organization with no members (nothing deleted, nothing given to a customer) and can be claimed only by an operator (`scripts/platform_admin.py claim-legacy`). Downgrade restores the Phase 02 shape and **refuses** when planning data belongs to more than one organization. Verified on SQLite and PostgreSQL (`test_migrations_wave1.py`). The local dev DB was upgraded to head (it was empty; no quarantine org was needed).

## 7. Authentication implementation

- Argon2id (`argon2-cffi` defaults, RFC 9106 low-memory profile); a reduced cost profile is selectable only when `APP_ENV=test`. Transparent rehash on login. Password policy: 12–128 chars, not repetitive, not equal to email.
- Login creates a server-side `auth_sessions` row. Cookies: `mc_access` (HS256 JWT, 15 min, HttpOnly, SameSite=Lax, Path=/api), `mc_refresh` (opaque 256-bit, SHA-256 stored, HttpOnly, SameSite=Strict, Path=/api/v1/auth), `mc_csrf` (readable; HMAC bound to the session). `Secure` + HSTS in preview/production.
- Every request re-checks the session (not revoked/expired) and user status, so logout, logout-all, password change/reset take effect immediately even for unexpired access tokens.
- Refresh rotation; presenting an already-used refresh token revokes the whole session (theft detection).
- CSRF: signed double-submit token required for every cookie-authenticated unsafe request; plus `Origin`/`Sec-Fetch-Site` cross-site rejection. Bearer tokens are accepted for non-browser clients (no CSRF needed).
- Anti-enumeration: identical login failures for unknown email / wrong password / disabled account, with constant-work dummy hash verification; identical forgot-password responses. (Registration necessarily reveals an existing email; mitigated by rate limiting.)
- Rate limits (in-process): login 30/15 min per IP and 10/15 min per email; register 10/h per IP; forgot 10/h per IP and 3/h per email; reset, verify, refresh, invitations, org creation and bulk import are also limited.
- Email: real SMTP sender when `COURIER_SMTP_HOST` is set. Without it, nothing pretends to send: responses report `email_delivery: "not_configured"` and invitations return a one-time accept link to the inviting admin. **SMTP delivery itself has not been tested against a real mail server.**

## 8. Authorization and permission matrix

| Permission | Owner | Admin | Ops mgr | Dispatcher | Courier | Finance | Viewer |
|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| organization.view | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| organization.manage | ✓ | ✓ | | | | | |
| organization.ownership | ✓ | | | | | | |
| members.view | ✓ | ✓ | ✓ | | | ✓ | |
| members.manage | ✓ | ✓ | | | | | |
| shipments.view | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| shipments.create / update | ✓ | ✓ | ✓ | ✓ | | | |
| shipments.cancel | ✓ | ✓ | ✓ | | | | |
| shipments.track | ✓ | ✓ | ✓ | ✓ | ✓ | | |
| couriers.view / vehicles.view | ✓ | ✓ | ✓ | ✓ | | | ✓ |
| couriers.manage / vehicles.manage | ✓ | ✓ | ✓ | | | | |
| dispatch.view | ✓ | ✓ | ✓ | ✓ | ✓ | | ✓ |
| dispatch.manage | ✓ | ✓ | ✓ | ✓ | | | |
| planning.view | ✓ | ✓ | ✓ | ✓ | | | ✓ |
| planning.manage | ✓ | ✓ | ✓ | ✓ | | | |
| analytics.view | ✓ | ✓ | ✓ | | | ✓ | |
| billing.view / billing.manage | ✓ | ✓ | | | | ✓ | |

Escalation rules (`core/permissions.py`): a role may be granted only if its permission set is a subset of the grantor's; the owner role needs `organization.ownership`; non-owners manage only lower-ranked members; nobody changes their own role; the last active owner cannot be demoted, removed or leave. Platform admin (`users.is_platform_admin`) is settable only via CLI, sees organization metadata and can suspend/archive organizations, and is **not** granted tenant business data. Shipment transitions require a target-specific permission (cancel → `shipments.cancel`, submit → `shipments.update`, operational → `shipments.track`).

## 9. Tenant isolation strategy

1. Tenant context comes only from an **active membership** of the authenticated user; the client-supplied organization id (path or `X-Organization-Id`) merely selects among the user's own memberships. Unknown and foreign organizations both return 404. Suspended/archived organizations return 403 to their members.
2. `TenantRepository` filters every query by `organization_id` and offers no unscoped get-by-id; `PlanningRepository` is constructed per organization. Foreign ids are indistinguishable from missing ids (404).
3. Composite `(organization_id, id)` foreign keys make cross-tenant references (parcel→shipment, assignment→shipment/dispatch, dispatch→courier/vehicle, road→location, shipment→address) impossible in the database.
4. Inserts always take `organization_id` from the server context (`TenantRepository.add`); request schemas forbid unknown fields.

PostgreSQL Row-Level Security was evaluated and **deferred**: with a shared pool it requires per-transaction `SET LOCAL app.org_id` and careful handling of cross-tenant system paths (auth, platform admin, migrations). The composite-FK + repository approach is enforced and tested now; RLS is recorded as Wave 4 (Phase 12) defense-in-depth work.

## 10. Security tests and results

All pass on PostgreSQL. The 10 mandated acceptance tests map to:

| # | Requirement | Test(s) |
|---|---|---|
| 1 | Unauthenticated access rejected | `test_auth::test_unauthenticated_requests_are_rejected` |
| 2 | Non-member cannot access organization | `test_tenant_isolation::test_b_cannot_use_a_org_path_or_header`, `test_organizations_rbac::test_unknown_and_malformed_org_ids_are_404` |
| 3 | Org A cannot read B's shipment by changing ids | `test_tenant_isolation::test_b_cannot_read_a_resources_via_own_org_path`, `..._modify_or_delete_...` |
| 4 | Org A cannot assign B's courier/vehicle | `test_tenant_isolation::test_b_cannot_assign_a_courier_vehicle_or_shipment`, `test_database_rejects_cross_tenant_references` |
| 5 | Dispatcher cannot do owner-only actions | `test_organizations_rbac::test_privilege_escalation_is_blocked` |
| 6 | Courier cannot modify admin resources | `test_organizations_rbac::test_courier_cannot_modify_administrative_resources` |
| 7 | Invalid shipment transitions rejected | `test_shipments::test_invalid_transitions_rejected`, `test_full_delivery_lifecycle_records_history` |
| 8 | Duplicate active assignments prevented | `test_fleet_dispatch::test_shipment_assignment_rules`, `test_concurrent_requests_cannot_double_book[shipment]` |
| 9 | Revoked membership loses access | `test_organizations_rbac::test_revoked_membership_loses_access_immediately` |
| 10 | Credentials absent from responses/logs | `test_auth::test_secrets_never_leak_into_responses_or_logs` |

Also covered: CSRF/origin (API and legacy planner), cookie flags and security headers, refresh reuse detection, logout replay, rate limiting, password reset single use, privilege escalation, last-owner protection, platform admin non-access, planner workspace isolation, append-only events (PG trigger), concurrent courier double-booking.

## 11. Shipment features

Create (draft or submitted; ≤100 parcels), detail, list with search (tracking number, reference, recipient, city, postcode; LIKE wildcards escaped), status/service/priority/date filters, `unassigned=true`, pagination (≤100 per page), lookup by tracking number, edit with optimistic locking while `draft/created/awaiting_pickup`, lifecycle transitions with location/coordinates/notes/time, cancellation with reason (blocked while on a dispatch), manual tracking events (append-only), parcel add/edit/remove under lifecycle rules, bulk create (≤100, all-or-nothing, per-record errors). Tracking numbers: `MC` + 11 random Crockford base32 chars + check char (non-enumerable, globally unique). Units: grams and millimetres stored as integers, money in integer minor units + ISO currency.

Lifecycle: `draft→created|cancelled`; `created→awaiting_pickup|picked_up|cancelled`; `awaiting_pickup→picked_up|cancelled`; `picked_up→at_facility|in_transit|out_for_delivery`; `at_facility→in_transit|out_for_delivery|returned`; `in_transit→at_facility|out_for_delivery|returned`; `out_for_delivery→delivered|delivery_failed`; `delivery_failed→out_for_delivery|at_facility|returned`; `delivered`, `returned`, `cancelled` are terminal.

## 12. Courier and fleet features

Couriers: CRUD (no hard delete; employment status instead), optional link to a login of the same organization (unique per org), availability `available/assigned/on_duty/off_duty/unavailable` where `assigned`/`on_duty` are dispatch-managed. Vehicles: unique registration per organization (normalised upper-case), type, capacity value + unit (`kg`, `m3`, `parcels`), make/model, status `active/maintenance/retired`, availability `available/assigned/in_use/unavailable`; status/capacity locked while reserved. Optimistic locking on both.

## 13. Dispatch features

States `draft→planned→assigned→ready→in_progress→completed`, with `planned↔draft`, `assigned→planned`, `ready→assigned` and cancellation before departure. `assigned` reserves the courier and vehicle (must be available and active); `ready` requires ≥1 shipment and capacity within limits; `in_progress` records departure, sets courier `on_duty` / vehicle `in_use` and moves eligible shipments to `out_for_delivery` (pickup stops in `created/awaiting_pickup` are left unchanged); `completed` is refused while any shipment is still out for delivery, then completes assignments and releases resources; cancellation releases resources and assignments. Assignment eligibility: `created, awaiting_pickup, picked_up, at_facility, in_transit, delivery_failed`. Assignment rows are never deleted (history: active/removed/completed with who/when/why) and each assignment writes a shipment tracking event. `sequence` on assignments is the hook for Wave 2 route stops.

## 14. API endpoints

`docs/architecture/API_ARCHITECTURE.md` lists all 61 `/api/v1` business endpoints plus the preserved planner routes.

## 15. Frontend screens

Login, registration (with optional company creation), forgot/reset password, email verification, invitation acceptance, organization onboarding; header organization switcher, role badge, sign out; Shipments (filters/search/pagination/empty/error states, creation form with addresses and multiple parcels); Shipment detail (summary, addresses, parcels CRUD, lifecycle actions filtered by role and state, tracking timeline, add event, edit form); Couriers and Vehicles (list, filters, create/edit, availability controls); Dispatch list and detail (resource selection, capacity meter, add/remove shipments, lifecycle actions, assignment history); Organization (settings, members with grantable-role-only selects, invitations with one-time link, role matrix, audit log, profile, password change, sign out everywhere). Navigation and controls are permission-aware; the server remains the authority. Existing planner pages are preserved and keyed per organization; exports use authenticated downloads. The visual redesign remains Wave 4.

## 16. Dependencies added or changed

Python runtime: `argon2-cffi==25.1.0` (+ `argon2-cffi-bindings==26.2.0`, `cffi==2.1.1`, `pycparser==3.12`), `PyJWT==2.15.1` — pinned in both lock files and `pyproject.toml`. Frontend: no new packages; `npm install` created `frontend/package-lock.json`. Browser verification used `playwright-core` installed only in a temporary scratch directory (not added to the repository).

## 17. Tests executed and exact counts

| Run | Command | Result |
|---|---|---|
| PostgreSQL 17 (disposable DB, migrated to head, dropped after) | `scripts\run-postgres-tests.ps1` | **225 passed**, 0 skipped, 1 warning (29.1 s) |
| SQLite (standard runner) | `run-tests.ps1` | **220 passed, 5 skipped** (PG-only), 1 warning (21.1 s) |

Per file: algorithms 42, legacy API 21, database foundation 10, feasibility 17, pipeline 48, PG integration 2 (= 140 Phase 02 tests, all still passing) + auth 19, organizations/RBAC 17, shipments 24, fleet/dispatch 14, tenant isolation 8, Wave 1 migrations 3 (= 85 new). The warning is Starlette TestClient's `httpx2` deprecation notice.

Live verification against `uvicorn` on `127.0.0.1:8017` with the migrated dev DB: 28/28 HTTP checks (SPA + CSP, readiness, invite flow, role denials, full dispatch run, planner optimise, PDF export, refresh, logout). Browser: 17/17 checks in headless Microsoft Edge (registration, shipment create with two parcels, lifecycle, fleet, dispatch run, planner, invitation link, role matrix, phone-width no-overflow, sign out) with 0 runtime errors. These used clearly labelled `@example.test` accounts in the **local dev database**; the server was stopped afterwards.

## 18. Build and type-check

`npm run typecheck` (tsc 6, strict): pass. `npm run build`: pass (`app.js` 404 KB, `app.css` 46 KB); `frontend/dist` rebuilt.

## 19. Known issues

- Rate limiter is in-process: limits are per instance and keyed on the socket peer address (behind a proxy all clients share one key). Redis-backed limiting is Wave 4.
- SMTP sender is implemented but untested against a real server.
- Invitation acceptance requires the matching email but not a *verified* email (verification cannot be required while SMTP is optional); invitation tokens are the secret.
- Couriers can view all organization shipments and record tracking on any of them; per-courier scoping is planned with the courier app (Wave 5).
- One reserving dispatch per courier/vehicle at a time (no future-dated multi-booking calendar).
- Legacy planner endpoints have no request body size cap (new `/api/v1` endpoints cap at 1 MB); planner writes still run synchronously in async handlers (pre-existing).
- No frontend unit/component test suite exists; the browser walkthrough is a scratch script, not yet a repository test.

## 20. Unimplemented requirements (deliberately out of Wave 1 scope or deferred)

PostgreSQL RLS (evaluated, deferred), branches/sub-organizations, customer accounts/portal (Wave 3), public tracking page (Wave 2), billing/analytics (Wave 3), Redis/background workers, MFA/SSO, account lockout notification emails, CSV upload UI for bulk shipments (API exists), audit-log export.

## 21. Git status

Branch `main` (tracking `origin/main`). Nothing committed or pushed. See `HANDOFF.md` for the changed-file summary.

## 22. Systems not modified

No production database, Vercel project/setting/deployment, academic repository, academic remote or academic deployment was accessed or modified. Only the local Compose PostgreSQL (dev DB upgraded to head; disposable test DBs created and dropped) and local files were changed.

## 23. Documentation updated

`docs/development/`: `MASTER_ROADMAP.md`, `IMPLEMENTATION_TRACKER.md`, `CHANGELOG.md`, `HANDOFF.md`, `SECURITY_AUDIT.md`, `TECHNICAL_DEBT.md`, `TEST_BASELINE.md`, `LOCAL_DEVELOPMENT.md`, `DATABASE_MIGRATIONS.md`, this report. `docs/architecture/`: `SYSTEM_ARCHITECTURE.md`, `DATABASE_DESIGN.md`, `API_ARCHITECTURE.md`, `SECURITY_ARCHITECTURE.md` (new).

## 24. Next steps (Wave 2: Phases 06–07)

See `HANDOFF.md` § Next execution wave.
