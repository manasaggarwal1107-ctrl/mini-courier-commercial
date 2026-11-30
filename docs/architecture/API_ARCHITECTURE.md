# API Architecture

Schema head `20261129_0010`. 169 `/api/v1` commercial routes (up from 136) plus planner and health routes. Route table: `backend/app/api/routes.py` (commercial API) and `backend/app/main.py` (planner and health). Security pipeline: `SECURITY_ARCHITECTURE.md`.

## Conventions

- Versioned prefix `/api/v1`. Tenant resources live under `/api/v1/organizations/{org_id}/...`; the org id must belong to one of the caller's active memberships (otherwise 404).
- JSON bodies; unknown fields are rejected (422). Body cap 1 MB on every `/api` route (middleware).
- Errors: `{"error": {"code", "message", "details"}}`. 400 invalid JSON/token, 401 unauthenticated, 403 forbidden/CSRF/cross-site/inactive org, 404 not found (also used for foreign-tenant ids), 409 conflict (state machine, stale version, double booking, duplicates, capacity), 413 too large, 422 validation (`details` = `[{field, message}]` or per-record for bulk), 402 plan/subscription (`subscription_inactive`, `feature_not_in_plan`, `plan_limit_reached`), 429 rate limited / quota, 503 temporarily unavailable; 5xx bodies carry `details.request_id`. Every response has `X-Request-ID`.
- Collections: `?limit=&offset=` (default 25, max 100; members/couriers/vehicles max 200) → `{"items": [...], "pagination": {"limit", "offset", "total"}}`.
- Timestamps: ISO 8601 UTC (`Z`). Naive inputs are treated as UTC. Money: integer minor units + ISO currency. Weights in kg (≤3 dp), dimensions in cm (≤1 dp) on the wire; stored as grams/mm.
- Optimistic concurrency: PATCH bodies for shipments, couriers, vehicles and dispatches must carry the current `version`; mismatch → 409 `stale_version`.
- Cookie-authenticated unsafe requests need `X-CSRF-Token` (value of the `mc_csrf` cookie).

## Authentication and account (`/api/v1/auth`)

| Method | Path | Auth | Purpose |
|---|---|---|---|
| POST | `/register` | none | `{email, full_name, password, organization_name?}` → creates user (+ org as owner), starts session, 201 `me` |
| POST | `/login` | none | `{email, password}` → session cookies + `me` |
| POST | `/refresh` | refresh cookie | rotate tokens |
| POST | `/logout` | optional | revoke current session, clear cookies |
| POST | `/logout-all` | required | revoke all of the user's sessions |
| GET/PATCH | `/me` | required | session user, memberships with permissions, `csrf_token`, `email_delivery`; PATCH `{full_name}` |
| POST | `/password/forgot` | none | always 202 (no enumeration) |
| POST | `/password/reset` | none | `{token, new_password}` |
| POST | `/password/change` | required | `{current_password, new_password}` |
| POST | `/email/verify` | none | `{token}` |
| POST | `/email/resend` | required | resend verification |
| POST | `/api/v1/invitations/accept` | required | `{token}` (invitee email must match) |

## Organizations (`/api/v1/organizations`)

| Method | Path | Permission |
|---|---|---|
| GET / POST | `` | authenticated (list memberships / create org, caller becomes owner) |
| GET / PATCH | `/{org_id}` | organization.view / organization.manage |
| GET | `/{org_id}/roles` | organization.view |
| GET | `/{org_id}/members?status=active\|revoked` | members.view |
| PATCH / DELETE | `/{org_id}/members/{membership_id}` | members.manage + escalation rules |
| POST | `/{org_id}/leave` | member (not last owner) |
| GET / POST | `/{org_id}/invitations` | members.manage (POST returns `email_delivery`: `sent`, `dev_outbox`, `failed` or `not_configured`; the one-time `accept_path` is returned **only** when the server has no mailer at all, which production never allows) |
| DELETE | `/{org_id}/invitations/{invitation_id}` | members.manage |
| GET | `/{org_id}/audit-events` | organization.manage |

Platform (CLI-granted `is_platform_admin` only): `GET /api/v1/platform/organizations`, `PATCH /api/v1/platform/organizations/{org_id}/status` `{status: active|suspended|archived}`.

## Shipments (`/api/v1/organizations/{org_id}/shipments`)

| Method | Path | Permission | Notes |
|---|---|---|---|
| GET | `` | shipments.view | filters: `q`, `status` (comma list), `service_type`, `priority`, `created_from/to`, `expected_delivery_from/to`, `unassigned=true` |
| POST | `` | shipments.create | `{sender, recipient, parcels[], service_type, priority, currency, declared_value_minor, delivery_instructions, expected_pickup_at, expected_delivery_at, reference, submit}` |
| POST | `/bulk` | shipments.create | `{shipments: [≤100]}` all-or-nothing, per-index errors |
| GET | `/options` | shipments.view | statuses, transition map, enums |
| GET | `/by-tracking/{tracking_number}` | shipments.view | |
| GET / PATCH | `/{shipment_id}` | shipments.view / shipments.update | PATCH only while draft/created/awaiting_pickup |
| POST | `/{shipment_id}/transitions` | target-specific | `{status, occurred_at?, location_text?, latitude?, longitude?, description?, reason?}` |
| POST | `/{shipment_id}/cancel` | shipments.cancel | `{reason}` |
| GET / POST | `/{shipment_id}/events` | shipments.view / shipments.track | POST types: note, scan, location_update, exception, delivery_attempt, customer_contact |
| GET / POST | `/{shipment_id}/parcels` | shipments.view / shipments.update | |
| PATCH / DELETE | `/{shipment_id}/parcels/{parcel_id}` | shipments.update | editable window; submitted shipments keep ≥1 parcel |

## Fleet (`/api/v1/organizations/{org_id}`)

| Method | Path | Permission |
|---|---|---|
| GET / POST | `/couriers` (filters `q`, `availability`, `employment_status`) | couriers.view / couriers.manage |
| GET / PATCH | `/couriers/{courier_id}` | couriers.view / couriers.manage |
| POST | `/couriers/{courier_id}/availability` `{available\|off_duty\|unavailable}` | couriers.manage |
| GET / POST | `/vehicles` (filters `q`, `status`, `availability`, `vehicle_type`) | vehicles.view / vehicles.manage |
| GET / PATCH | `/vehicles/{vehicle_id}` | vehicles.view / vehicles.manage |
| POST | `/vehicles/{vehicle_id}/availability` `{available\|unavailable}` | vehicles.manage |

## Dispatch (`/api/v1/organizations/{org_id}/dispatches`)

| Method | Path | Permission |
|---|---|---|
| GET / POST | `` (filters `status`, `courier_id`, `vehicle_id`) | dispatch.view / dispatch.manage |
| GET | `/options` | dispatch.view |
| GET / PATCH | `/{dispatch_id}` | dispatch.view / dispatch.manage |
| POST | `/{dispatch_id}/transitions` `{status, reason?}` | dispatch.manage |
| POST | `/{dispatch_id}/assignments` `{shipment_ids: [≤200]}` | dispatch.manage |
| DELETE | `/{dispatch_id}/assignments/{shipment_id}` `{reason?}` | dispatch.manage |

Dispatch detail includes courier/vehicle, active and historical assignments, load (parcels, kg, m³) and capacity utilisation.

## Planner and algorithm endpoints (preserved)

All Phase 02 routes keep their paths, request and response shapes under both `/api/...` and `/api/v1/...`: `state, result, dashboard, reset, parcels (+ /page, /import, /{pid}), datasets/load, settings, graph (+ locations, roads, shortest-path), sort, knapsack, optimise, benchmark/run|latest, export/{kind}`. They now require authentication, an `X-Organization-Id` header naming an active membership, and `planning.view` (GET and read-only computations: sort, knapsack, shortest-path) or `planning.manage` (all writes). Each organization has its own planner workspace. `/api/learn/*` (stateless demos) and `/api/v1/health/live|ready` remain public.

## Future

OpenAPI generation, idempotency keys for creation endpoints, request/correlation ids, keyset pagination for large tenants, public tracking endpoint (Wave 2), webhooks (Wave 5).


## Wave 2 endpoints

Paths under `/api/v1/organizations/{org_id}` unless absolute. Permission in brackets.

**Route optimisation (06)**: `GET /depots` [dispatch.view], `POST /depots`, `PATCH /depots/{id}` [vehicles.manage]; `GET /route-plans?status=&dispatch_id=` [dispatch.view]; `POST /route-plans` [dispatch.manage] `{dispatch_ids, shipment_ids?, depot_id, method, start_at?, pickup_service_minutes, delivery_service_minutes, max_route_minutes?}`; `GET /route-plans/compare?a=&b=`; `GET /route-plans/{id}`; `POST /route-plans/{id}/accept|reject` [dispatch.manage] (409 `stale_plan`, `plan_not_proposed`); `POST /dispatches/{id}/reoptimize` [dispatch.manage]; `GET /dispatches/{id}/route`, `GET /dispatches/{id}/timeline` [dispatch.view].

**Delivery operations (07)**: `GET /courier/me`, `GET /courier/dispatches`, `GET /courier/dispatches/{id}`, `POST /courier/dispatches/{id}/actions` (Idempotency-Key required), `POST /courier/dispatches/{id}/sync` (<= 100 actions), `POST /courier/proof-files` [courier.operate + linked active courier profile; own dispatches only]; `GET /shipments/{id}/proof`, `GET /shipments/{id}/proof/files/{object_id}` [shipments.view]; `GET /operations/live`, `GET /operations/exceptions` [dispatch.view]; `POST /operations/exceptions/{id}/resolve` [dispatch.manage]; `GET /api/v1/public/tracking/{tracking_number}` (anonymous, rate limited).

**Customers & portal (08)**: `GET/POST /customers`, `GET/PATCH /customers/{id}`, `POST /customers/{id}/invitations`, `DELETE /customers/{id}/accounts/{account_id}` [customers.view / customers.manage]; portal (customer account required, no staff permissions): `GET /api/v1/portal/accounts`, `POST /api/v1/portal/invitations/accept`, and under `/api/v1/portal/{org_id}`: `GET /dashboard`, `GET/POST /shipments`, `GET /shipments/{id}`, `POST /shipments/{id}/cancel`, `GET/PATCH /account`, `GET /invoices`, `GET /invoices/{id}`, `GET /invoices/{id}/pdf`, `GET /payments`.

**Finance (09)** [billing.view to read, billing.manage to change]: `GET/POST /tax-rates`, `PATCH /tax-rates/{id}`; `GET/POST /pricing-zones`; `GET/POST /rate-cards`, `PATCH /rate-cards/{id}`; `POST /pricing/quote`; `GET/POST /shipments/{id}/charges`; `GET /billing/uninvoiced?customer_id=`; `GET/POST /invoices`, `GET/DELETE /invoices/{id}`, `POST /invoices/{id}/issue|void|credit-notes`, `GET /invoices/{id}/pdf`; `GET/POST /payments` (Idempotency-Key required), `GET /payments/{id}`, `POST /payments/{id}/allocations|void|refunds`; `POST /api/v1/webhooks/payments/{provider}` -> 404 `payment_provider_not_configured`.

**Analytics (10)**: `GET /analytics/operations|customers|fleet` [analytics.view], `GET /analytics/finance` [billing.view], `GET /exports/{shipments|deliveries|dispatches|customers|invoices|payments}` [analytics.view + per-report permission]; all accept `period=` and `start_date`/`end_date` for `custom`.

New conventions: `Idempotency-Key` header (replays return `Idempotent-Replayed: true`; reuse with another body -> 422 `idempotency_key_reused`); binary/CSV responses (`application/pdf`, `image/png|jpeg`, `text/csv`) with `Content-Disposition`; public tracking adds `X-Robots-Tag: noindex`.


## Final wave additions (Phases 12-15)

Authentication also accepts `Authorization: Bearer mck_…` organization API keys on tenant routes only (see `docs/integrations/API_GUIDE.md`).

| Method | Path | Permission | Purpose |
|---|---|---|---|
| GET | `/api/v1/auth/sessions` | authenticated | own active sessions (IP prefix only) |
| DELETE | `/api/v1/auth/sessions/{session_id}` | authenticated | revoke one own session |
| GET | `{org}/insights/eta-risk[?dispatch_id=]` | insights.view + plan `ai_insights` | rule-based delay risk for open stops |
| POST | `{org}/insights/exceptions/{exception_id}/triage` | insights.view | triage suggestion → pending recommendation |
| POST | `{org}/insights/recommendations/{id}/decision` | insights.view + dispatch.manage | `{decision: approve\|reject, note?}` (human approval) |
| POST | `{org}/insights/questions` | insights.view (+ metric permission) | `{question}` → approved metric answer |
| GET | `{org}/insights/forecast` | insights.view + analytics.view | baseline volume forecast |
| GET | `{org}/insights/audit` | insights.view | AI audit trail |
| GET/POST | `{org}/api-keys` | integrations.manage (+ plan `api_access`) | list / create (secret shown once) |
| DELETE | `{org}/api-keys/{key_id}` | integrations.manage | revoke |
| GET/POST | `{org}/webhooks` | integrations.manage (+ plan `webhooks`) | list / create |
| PATCH | `{org}/webhooks/{id}` | integrations.manage | `{active?, events?}` |
| POST | `{org}/webhooks/{id}/rotate-secret`, `/test` | integrations.manage | rotate signing secret / queue a test event |
| GET | `{org}/webhooks/{id}/deliveries` | integrations.manage | delivery attempts |
| GET | `/api/v1/plans` | authenticated | public plan catalogue (concept prices) |
| GET | `{org}/subscription` | subscription.view | plan, effective status, features, usage, warnings |
| POST | `{org}/subscription/plan`, `/subscription/cancel` | subscription.manage | change plan (upgrade now / downgrade at period end), cancel at period end |
| GET/POST/DELETE | `{org}/support-access[/{grant_id}]` | subscription.manage | time-limited support grants |
| GET/POST | `{org}/requests` | subscription.manage (closure: ownership) | data export / account closure requests |
| GET | `{org}/data-export` | organization.manage | JSON export of core records |
| POST | `/api/v1/webhooks/billing/{provider}` | signature | subscription provider events (sandbox only) |
| GET | `/api/v1/platform/overview`, `/security-events`, `/metrics` | platform admin | aggregates, security events, metrics |
| PATCH | `/api/v1/platform/organizations/{org_id}/subscription` | platform admin | set subscription status |
| GET | `/api/v1/platform/organizations/{org_id}/support/shipments` | platform admin + active grant | minimal audited support view |

Unsafe tenant requests additionally pass the subscription write gate (`commercial_exempt` routes listed in `COMMERCIAL_MODEL.md`).
