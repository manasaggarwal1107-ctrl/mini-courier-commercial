# Security Architecture

Applies to schema `20261129_0010` (Wave 2 and Phase 12-15 additions at the end; threat model: `THREAT_MODEL.md`). Source of truth: `backend/app/api/framework.py`, `backend/app/core/permissions.py`, `backend/app/core/security.py`, `backend/app/repositories/tenant.py`.

## Request pipeline

Every `/api/v1` business endpoint is built by `framework.endpoint()`, which always executes, in order:

```mermaid
flowchart LR
  R[Request] --> O{Unsafe method?}
  O -- yes --> X[Reject cross-site Origin / Sec-Fetch-Site; 1 MB body cap]
  O -- no --> A
  X --> A[Authenticate: JWT access cookie or Bearer -> auth_sessions row not revoked/expired -> user active]
  A --> C{Cookie auth + unsafe?}
  C -- yes --> CS[CSRF header == HMAC(secret, session id)]
  C -- no --> T
  CS --> T[Tenant: ACTIVE membership of this user in org_id; org status active]
  T --> P[Coarse permission from route table]
  P --> H[Service handler in ONE DB transaction; fine-grained checks via ctx.require]
```

Legacy planner endpoints (`/api/*`, `/api/v1/*` aliases) run the same `authenticate` + `resolve_tenant` + permission (`planning.view` for reads, `planning.manage` for writes) using the `X-Organization-Id` header. Stateless learning demos and health checks are the only anonymous routes.

## Sessions and tokens

| Artifact | Storage | Lifetime | Notes |
|---|---|---|---|
| Access token (`mc_access`) | HttpOnly cookie, SameSite=Lax, Path=/api | 15 min | HS256 JWT `{sub, sid, typ, iss, iat, exp}`; validated + session row checked every request |
| Refresh token (`mc_refresh`) | HttpOnly cookie, SameSite=Strict, Path=/api/v1/auth | session (14 days) | 256-bit opaque; only SHA-256 stored; rotated on use; reuse revokes the session |
| CSRF token (`mc_csrf`) | JS-readable cookie, echoed as `X-CSRF-Token` | session | HMAC-SHA256(secret, session id) |
| Password reset / email verification | emailed link | 1 h / 3 days | opaque, SHA-256 stored, single use; older tokens invalidated |
| Invitation | emailed or shown once to the inviter | 7 days | opaque, SHA-256 stored, single use, bound to invitee email |

`Secure` cookies and HSTS are enabled for `APP_ENV=preview|production`. `COURIER_AUTH_SECRET` (≥32 chars) is mandatory there; development uses an ephemeral key.

Revocation is immediate because the session row is checked on every request: logout (current session), logout-all, password change (other sessions), password reset (all sessions), refresh-token reuse (that session). Membership revocation is immediate because tenant context is re-resolved every request.

## Passwords

Argon2id via `argon2-cffi` defaults (t=3, m=64 MiB, p=4); rehash on login when parameters change. Unknown users still incur a dummy verification. 12–128 characters, not repetitive, not equal to the email. Hashes are never serialized; a test asserts none of password, hash prefix, token hash or refresh token appear in responses or logs.

## Authorization model

Seven organization roles map to 21 permissions (matrix in `WAVE_1_IMPLEMENTATION_REPORT.md` §8 and live at `GET /api/v1/organizations/{id}/roles`). Rules that prevent privilege escalation:

- grant role R only if `permissions(R) ⊆ permissions(actor)`; the owner role additionally requires `organization.ownership` (owners only);
- non-owners can manage only members of a strictly lower rank; nobody can change their own role;
- the last active owner cannot be demoted, removed or leave;
- `is_platform_admin` cannot be set through any API (CLI only) and never grants tenant data access.

## Tenant isolation layers

1. Membership-derived tenant context (client ids only select; foreign = 404).
2. `TenantRepository` / org-bound `PlanningRepository`: every query filtered by organization; no unscoped primary-key loads.
3. Composite `(organization_id, id)` foreign keys between tenant tables.
4. `extra="forbid"` request schemas; `organization_id` always set server-side.

Deferred: PostgreSQL Row-Level Security (requires `SET LOCAL` per transaction with pooling and explicit bypass for auth/platform paths) — planned for Phase 12.

## Integrity controls

Append-only `shipment_events` and `audit_events` (no API to modify; PostgreSQL trigger rejects UPDATE/DELETE except the FK-driven `actor_user_id` nulling). Optimistic locking (`version`) on shipments, couriers, vehicles, dispatches. Double-booking prevented by row locks (`FOR UPDATE OF <table>`) plus partial unique indexes `uq_dispatches_active_courier`, `uq_dispatches_active_vehicle`, `uq_dispatch_assignments_active_shipment`.

## Headers

`Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`, `Cache-Control: no-store` on all `/api/` responses, HSTS in preview/production. No CORS middleware: the SPA is same-origin and cross-origin browser calls are refused.

## Known gaps

See `docs/development/SECURITY_AUDIT.md` (open findings) and `TECHNICAL_DEBT.md`.


## Wave 2 additions

- **Courier scope**: the courier role holds only `organization.view` + `courier.operate`; courier endpoints require a linked active courier profile and only reach dispatches assigned to it.
- **Customer portal**: separate context from `customer_accounts`; no staff permissions; every query filtered by organization and customer.
- **Public tracking**: anonymous, field whitelist (city-level only), uniform 404, per-IP and per-number rate limits, `no-store`, `noindex`.
- **Idempotency**: courier actions and payments require `Idempotency-Key`; stored responses are replayed; key reuse with a different body is rejected.
- **Shared rate limiting**: PostgreSQL fixed-window buckets (hashed keys) across instances; `COURIER_TRUSTED_PROXY_HOPS` selects the client IP behind proxies.
- **Uploads**: proof images only, PNG/JPEG magic bytes must match, <= 700 KB, server-generated keys, metadata only in PostgreSQL; local-dev storage refused in preview/production.
- **History integrity**: append-only or column-guarded triggers on route plans/stops, dispatch events, proofs, stored objects, pricing snapshots, issued invoices and lines, credit notes, payments, allocations and refunds.
- **Exports**: same tenant and permission checks as screens, audit-logged, formula-injection escaping, row cap.
- **Headers**: `Permissions-Policy` allows geolocation for the same origin only (courier delivery location); CSP `img-src` allows `blob:` for proof photos; everything else unchanged.

### Row-level security (Phase 12 — implemented, superseding the Wave 2 deferral)

**Roles.** Two database roles: the *owner/migration role* owns every table and runs Alembic (and therefore bypasses RLS), and the *runtime role* used by the web app and worker (`scripts/db_roles.py`: LOGIN, NOSUPERUSER, NOBYPASSRLS, NOCREATEDB, NOCREATEROLE, owns nothing, DML-only grants plus default privileges for future tables). RLS is enabled but deliberately not FORCEd, so only the owner bypasses it.

**Policies.** Migration `20261129_0009` enables RLS with policy `tenant_isolation` on 39 tenant tables (`USING` and `WITH CHECK` `organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid`) and on the three legacy planner child tables through their parent run; `20261129_0010` adds 8 more (AI audit, API keys, webhooks, subscriptions, usage, support grants, organization requests). Missing context ⇒ no rows visible, no rows writable.

**Context.** `app/db/tenancy.py::bind_tenant` runs `set_config('app.organization_id', <org>, true)` — transaction-local, so it disappears at COMMIT/ROLLBACK and a pooled connection can never carry a tenant into the next request. The organization is also stored on the SQLAlchemy session and re-applied by an `after_begin` listener to every later transaction of the same session. It is bound: in `resolve_tenant` (after the membership check), in the customer-portal resolver (after the customer-account check), for API keys (after the key lookup), in the planner repository (tenant-bound session factory), per job in the worker, and in `tenant_scope()` blocks for the few verified cross-organization reads (own customer accounts, platform support views), which flush pending changes before leaving the scope.

**Pre-tenant system paths** use narrow SECURITY DEFINER functions (owned by the owner role, `search_path` pinned, EXECUTE revoked from PUBLIC and granted to the runtime role): `courier_tracking_organization(text)` (org id of a non-draft tracking number), `courier_claim_jobs(int, int)` (claims queued/stale job ids with SKIP LOCKED), `courier_job_health()` (counts), `courier_api_key_lookup(text)` (key id + org), `courier_platform_org_summary()` (aggregates). None returns business content.

**Not under RLS (application-enforced, documented in `RLS_EXEMPT_TABLES`):** users, sessions, tokens, organizations, memberships, staff invitations, customer portal accounts and invitations (read before a tenant exists or listed across a user's own organizations), `audit_events` (nullable org), `idempotency_records` (user-scoped), `rate_limit_buckets`, `plans` (global catalogue), `billing_events` (provider dedupe). A test fails if a table with `organization_id` is neither covered nor listed.

**Verification.** `scripts/run-postgres-tests.ps1` runs the whole backend suite as a generated runtime role; `tests/test_rls.py` checks role attributes, owner bypass, missing/wrong context, cross-tenant UPDATE/INSERT refusal, pool/transaction cleanup, child tables and the SECURITY DEFINER functions. The app refuses to start in production when the connected role is a superuser, has BYPASSRLS or owns tenant tables.

**Rollback.** `alembic downgrade 20261128_0008` disables RLS and drops the policies/functions without touching data. Emergency alternative: connect the app temporarily as the owner role (development) — production startup refuses this by design.

## Phase 12-15 additions

- **Signing-key rotation**: JWTs carry `kid`; `COURIER_AUTH_SECRET_PREVIOUS` (comma-separated) keys verify existing access and CSRF tokens during the overlap; tokens without `kid` (issued before Phase 12) remain valid until expiry.
- **Sessions**: `GET /auth/sessions` (own sessions, IP truncated to /24 or /48), `DELETE /auth/sessions/{id}` (own only; others indistinguishable from unknown).
- **Verified email for invitations**: required in preview/production (override `COURIER_REQUIRE_VERIFIED_EMAIL`).
- **Headers**: CSP adds `object-src 'none'`, `worker-src 'self'`, `manifest-src 'self'`; plus `Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Resource-Policy: same-origin`, `X-Permitted-Cross-Domain-Policies: none`, extended `Permissions-Policy`. Hashed chunks are cached immutably; `index.html`/`sw.js` are `no-cache`.
- **Body cap** for every `/api` route (legacy planner included) via `BodyLimitMiddleware`.
- **Structured logging** with request/correlation ids, organization/actor/operation, duration and result; redaction of secrets (`app/core/observability.py`).
- **API keys** act as their creator with scopes ∩ current role permissions, only on their own organization's routes, rate limited and metered.
- **Webhooks**: derived per-endpoint secrets (never stored), HMAC-SHA256 signatures with timestamps, SSRF guard.
- **Entitlements** enforced server-side for new work only; history, export and account management never blocked.
- **Platform operators** see aggregates; business content only through owner-granted, audited support access.
- **Production configuration fails closed** (`AppSettings.production_problems`).
