# System Architecture

## Current state (final wave + remediation complete, schema `20261129_0011`)

A modular monolith: one Starlette process serves the versioned commercial API, the customer portal API, anonymous public tracking, the preserved planner/algorithm API, and the bundled React SPA (same origin). PostgreSQL is authoritative and also backs the shared rate limiter, idempotency records and the background job queue (processed by `scripts/run_worker.py`). No microservices, Redis or separate analytics store.

```mermaid
flowchart LR
  SPA[React SPA<br/>auth + org context] -->|cookies + CSRF + X-Organization-Id| Pipe
  subgraph Starlette process
    Pipe[api/framework.py<br/>origin/CSRF, authenticate, tenant, permission, 1 txn]
    Pipe --> Routes[api/routes.py<br/>/api/v1 route table]
    Pipe --> Planner[main.py planner routes<br/>/api + /api/v1 aliases]
    Routes --> Svc[services: identity, organizations,<br/>shipments, fleet, dispatch, email]
    Svc --> Domain[domain/lifecycle.py<br/>state machines, units, tracking ids]
    Svc --> TRepo[repositories/tenant.py<br/>org-scoped queries]
    Svc --> Route[routing/ engine<br/>savings, insertion, 2-opt, Or-opt]
    Svc --> Store[core/storage.py<br/>local-dev object store]
    Planner --> PSvc[PlannerService]
    PSvc --> PRepo[PlanningRepository bound to org]
    PSvc --> Algo[algorithms: merge sort, 0/1 knapsack,<br/>Dijkstra, nearest-neighbour TSP]
  end
  TRepo --> PG[(PostgreSQL 17)]
  PRepo --> PG
  Svc -. optional SMTP .-> Mail[(Mail server)]
```

### Module boundaries

| Layer | Responsibility | Must not |
|---|---|---|
| `api/framework.py` | security pipeline, transaction, error mapping, pagination helpers | contain business rules |
| `api/routes.py` | declare path → service, auth mode, tenant flag, permission | contain logic |
| `services/*` | application workflows and rules; audit events | parse raw HTTP |
| `domain/*` | pure rules (state machines, units, identifiers) | touch the DB |
| `repositories/*` | tenant-scoped queries | decide authorization |
| `db/*` | ORM mappings and constraints | import services |
| `schemas/*` | request validation (`extra="forbid"`) | — |
| `algorithms/*` | unchanged pure algorithm layer | depend on ORM/HTTP |

### Request lifecycle

See `SECURITY_ARCHITECTURE.md`. Each `/api/v1` request runs in a thread-pool worker with exactly one SQLAlchemy session/transaction (commit on success, rollback on any error). Legacy planner handlers resolve the tenant in a short transaction and then use the org-bound repository's own short transactions, as in Phase 02.

### Frontend

`AuthProvider` mirrors `/api/v1/auth/me` (user, memberships, permissions); `api.ts` sends the CSRF header and selected organization and transparently rotates the refresh token once on 401. Navigation and controls are filtered by permissions; the server remains authoritative. Planner pages are mounted inside a per-organization `AppProvider`. Hash routing (`#/shipments/<id>`, `#/dispatches/<id>`, token routes). Details: `FRONTEND_ARCHITECTURE.md` (Phase 02 baseline) plus `frontend/src/{auth,api,toast}.tsx` and `pages/`.

## Decisions recorded in Wave 1

- **Application-managed auth** (no paid IdP): Argon2id + server-side sessions + short JWT access + rotating refresh, cookie transport with CSRF. Rationale: same-origin SPA, immediate revocation, no external account needed.
- **Tenant isolation without RLS (yet)** *(superseded in Phase 12: RLS is implemented under a least-privilege runtime role — see `SECURITY_ARCHITECTURE.md`)*: membership-derived context + scoped repositories + composite FKs.
- **Legacy planner kept, tenant-scoped**: existing endpoints and algorithms preserved; each organization gets its own planner workspace.
- **Append-only history** for shipment events and audit events enforced by DB trigger on PostgreSQL.
- **Double-booking**: row locks + service rules + partial unique indexes.

## Decisions recorded in Wave 2

- **Heuristic routing in-process**, bounded (150 shipments / 15 dispatches / 4 s improvement per run); pure engine separated from distance/geocoding providers; no paid provider without approval.
- **Polling** for the live board (20 s); no SSE/WebSocket infrastructure until there is a measured need.
- **PostgreSQL-backed** shared rate limiter, idempotency and job queue instead of adding Redis/brokers.
- **Customer portal as a separate authorization context** (customer accounts), not a staff role.
- **Manual payments only**; gateway contract and webhook verifier ready, no live gateway.
- **On-demand analytics** over the OLTP schema with documented formulas; no pre-aggregation yet.
- **RLS still deferred** *(superseded in Phase 12; see the final-wave section below)*.

Phase documents: `ROUTING_ENGINE.md`, `REALTIME_EVENTS.md`, `CUSTOMER_PORTAL.md`, `FINANCIAL_MODEL.md`, `ANALYTICS_DEFINITIONS.md`.

## Deferred platform modules

Frontend redesign/design system, security and reliability hardening (RLS, observability, threat model, backup/restore), AI assistance (Wave 3); mobile apps, carrier/map/messaging/payment integrations, commercialization and production release (Wave 4).


## Final wave (Phases 11-15) additions

- **Database security:** the app and worker connect as a least-privilege runtime role; PostgreSQL RLS isolates tenants per transaction (`db/tenancy.py`); migrations run as the owner role.
- **Observability:** `core/observability.py` (request/correlation ids, structured redacted JSON logs, in-process metrics); body-limit middleware; generic error responses with request ids.
- **Storage:** `core/storage.py` adds an S3-compatible SigV4 adapter behind the same protocol.
- **AI:** `ai/` (pure rule/baseline modules + provider protocol) and `services/insights.py` (retrieval, audit, approval).
- **Integrations:** `services/integrations.py` (API keys, webhook emission and delivery via the job queue).
- **Commercial:** `services/commercial.py` (plans, subscriptions, entitlements, metering, sandbox billing webhook) and `services/platform_admin.py`.
- **Frontend:** design-system tokens and primitives, lazy page chunks, PWA manifest + service worker, courier offline queue (`src/offline/queue.ts`), pages Insights, Plan & usage, API & webhooks, Platform admin.
- **Worker:** `scripts/run_worker.py` supervises passes with signals, heartbeat and health; jobs: status notifications and webhook deliveries.

Still a modular monolith: one app process type + one worker process type + PostgreSQL; no Redis, no message broker (not needed at current scale; revisit with measurements). Deployment design: `docs/deployment/DEPLOYMENT_ARCHITECTURE.md`.
