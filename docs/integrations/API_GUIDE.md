# Integration Guide (API v1, webhooks, providers)

Status: API keys and webhooks are **implemented and tested locally**. No external integration (maps, geocoding, SMS, payments, accounting) is connected; their interfaces and sandbox adapters are listed at the end.

## Authentication

Create a key in **Administration → API & webhooks** (`integrations.manage`, plan feature `api_access`). The secret (`mck_…`) is shown once; only a SHA-256 digest is stored.

```
GET /api/v1/organizations/{org_id}/shipments
Authorization: Bearer mck_...
```

A key acts as its creator with permissions = creator's **current** role ∩ key scopes. **API keys are denied by default (fail closed):** a route accepts keys only when it is explicitly declared `api_keys=True` in the route table, and such a route must also declare a permission (checked when the app starts — a misdeclared route stops startup). Keys are accepted only on these organization routes:

| Method | Path under `/api/v1/organizations/{org_id}` | Needs scope |
|---|---|---|
| GET | `/shipments`, `/shipments/options`, `/shipments/{id}`, `/shipments/by-tracking/{n}`, `/shipments/{id}/events`, `/shipments/{id}/parcels` | `shipments:read` or `tracking:read` |
| POST | `/shipments`, `/shipments/bulk` | `shipments:write` |
| PATCH | `/shipments/{id}` | `shipments:write` |
| GET | `/dispatches`, `/dispatches/{id}`, `/dispatches/{id}/route`, `/dispatches/{id}/timeline` | `dispatch:read` |
| GET | `/analytics/operations`, `/analytics/customers`, `/analytics/fleet`, `/exports/{report}` | `analytics:read` (finance exports also need the creator's billing permission) |

Every other route — membership changes including `/leave`, invitations, API keys, webhooks, subscription, support access, data export, finance, AI insights, organization settings — answers **403 `api_key_not_allowed`** to a key regardless of its scopes. Identity, portal and platform endpoints answer 401. Revoked or expired keys, or a creator removed from the organization, stop working immediately; another organization's ids answer 404.

| Scope | Grants |
|---|---|
| `shipments:read` | list/get shipments, events, parcels, tracking lookup |
| `shipments:write` | + create and update shipments (`shipments.create`, `shipments.update`) |
| `tracking:read` | shipment read access for tracking integrations |
| `dispatch:read` | dispatch read access |
| `analytics:read` | analytics endpoints |

## Versioning, pagination, errors, limits

- Base path `/api/v1`. Breaking changes will use `/api/v2`; additive fields may appear in v1 responses at any time — ignore unknown fields.
- Lists: `?limit=` (1-100, default 25) and `?offset=`; responses `{"items": [...], "pagination": {"limit", "offset", "total"}}`.
- Errors: `{"error": {"code", "message", "details"}}` with HTTP 400 invalid JSON · 401 authentication · 402 plan/subscription (`feature_not_in_plan`, `plan_limit_reached`, `subscription_inactive`) · 403 permission · 404 not found (also used for other tenants' ids) · 409 conflict · 413 body > 1 MB · 422 validation (`details` = field list) · 429 rate limited / quota · 503 temporarily unavailable. 5xx bodies carry `details.request_id`; every response has an `X-Request-ID` header — quote it to support.
- Rate limits: 600 requests/minute per key (configurable) plus plan quota `api_requests_per_day`; every key request is metered.
- Idempotency: courier actions and payments require `Idempotency-Key`; **shipment creation accepts it optionally** (recommended for integrations — a retry then returns the original shipment instead of creating and billing a second one). Replays return the stored response with `Idempotent-Replayed: true`; reusing a key for a different request is rejected (422 `idempotency_key_reused`).

## Webhooks

Register an HTTPS endpoint and choose events (plan feature `webhooks`): `shipment.created`, `shipment.status_changed`, `dispatch.completed`, `invoice.issued` (the latter two are reserved names, not emitted yet). The response contains the signing secret (`whsec_…`); rotate it any time (`POST /webhooks/{id}/rotate-secret`).

Each delivery is a `POST` with JSON body
```json
{"id": "evt_…", "type": "shipment.status_changed", "version": 1, "created_at": "…Z",
 "organization_id": "…", "data": {"shipment_id": "…", "tracking_number": "MC…", "status_from": "created", "status_to": "picked_up", "occurred_at": "…Z"}}
```
and headers `Courier-Event-Id`, `Courier-Event-Type`, `Courier-Signature: t=<unix seconds>,v1=<hex>`. Payloads carry identifiers and statuses only — never names, addresses, phone numbers or e-mail addresses.

**Verify before parsing** (HMAC-SHA256 over `"{t}." + raw_body`, constant-time compare, reject if `|now - t| > 300 s`), then **dedupe on `Courier-Event-Id`** (delivery is at-least-once):

```python
import hashlib, hmac, time
def verify(secret: str, body: bytes, header: str, tolerance=300) -> bool:
    parts = dict(p.split("=", 1) for p in header.split(","))
    ts = int(parts["t"])
    if abs(time.time() - ts) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts.get("v1", ""))
```

Respond 2xx within 10 s. Non-2xx, timeouts and connection errors are retried with exponential backoff (2, 4, 8 … minutes, 8 attempts), every attempt is visible under `GET /webhooks/{id}/deliveries`, and after the last attempt the job stays failed (dead letter). Use `POST /webhooks/{id}/test` to send a test event. Endpoints must be public HTTPS (private/loopback addresses are refused) and **redirects are never followed** — a 3xx answer is recorded as a failed attempt (a redirect could otherwise point the delivery at an address that was never validated).

## Provider interfaces (no live provider connected)

| Integration | Interface / location | Current implementation | Status |
|---|---|---|---|
| Object storage | `ObjectStorage` (`app/core/storage.py`) | local dev store; S3-compatible SigV4 adapter | S3 adapter IMPLEMENTED — NOT VERIFIED against a live bucket |
| Email | mailer (`app/services/email.py`) | SMTP sender; capturing mailer in tests | SMTP untested against a real relay |
| Subscription billing | `SandboxBillingProvider` + `/api/v1/webhooks/billing/{provider}` (`app/services/commercial.py`) | signed sandbox simulator | REQUIRES EXTERNAL PROVIDER |
| Invoice payments | `PaymentProvider` (`app/payments.py`) | `NoPaymentProvider` (manual payments only) | REQUIRES EXTERNAL PROVIDER |
| Road routing / distances | routing engine uses straight-line estimates (`app/routing/geo.py`) | haversine + speed | REQUIRES OWNER APPROVAL (paid provider) |
| Geocoding / maps | none; addresses accept verified coordinates; courier links open OpenStreetMap in a new tab | — | REQUIRES OWNER APPROVAL |
| SMS | none | — | REQUIRES EXTERNAL PROVIDER |
| Accounting export | CSV exports (`/exports/{report}`) | CSV | XLSX / accounting-system connectors not built |
| AI model | `AIProvider` (`app/ai/providers.py`) | rules + mock | REQUIRES OWNER APPROVAL |

Each live adapter needs owner approval, sandbox credentials in the secret store, a contract test against the provider's sandbox, and an entry in this table moving it to VERIFIED.
