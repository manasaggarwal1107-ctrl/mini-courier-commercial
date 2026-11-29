# Delivery Operations and Event Architecture (Phase 07)

Code: `backend/app/services/courier_ops.py`, `public_tracking.py`, `live_ops.py`, `backend/app/api/idempotency.py`, `backend/app/core/storage.py`, models in `backend/app/db/tracking.py`.

## Courier access (Wave 1 limitation fixed)

The `courier` role now holds only `organization.view` and `courier.operate`. It no longer has `shipments.view`, `shipments.track` or `dispatch.view`, so organization-wide shipment/dispatch endpoints return 403. Courier endpoints (`/api/v1/organizations/{org}/courier/...`) additionally require the caller to be linked (`couriers.user_id`) to an **active** courier profile, and every dispatch/stop/shipment is reachable only through a dispatch assigned to that profile; anything else is 404. The courier view of a stop contains only what is needed to perform it (contact name/phone/company, address, parcel count/weight, delivery instructions) — no email, declared value or billing data.

## Actions

`POST .../courier/dispatches/{id}/actions` with one of: `start_run`, `arrive`, `depart`, `pickup`, `deliver` (proof required), `delivery_failed` (reason code required), `skip_stop` (pickups only, notes required), `report_exception`, `return_to_depot`. Every action validates the dispatch and stop state; shipment status changes go through the existing state machine (`created → picked_up → out_for_delivery → delivered | delivery_failed`, failed → `at_facility` on return to depot). A failed attempt opens an operational exception (severity high from the 3rd attempt).

## Event record

| Field | `shipment_events` | `dispatch_events` |
|---|---|---|
| event id, organization id | ✓ | ✓ |
| shipment / dispatch / stop | shipment + `dispatch_id` + `dispatch_stop_id` (new) | dispatch + stop + shipment |
| actor, source | `actor_user_id`, `source` (`courier`, `user`, `system`) | same |
| event time / server receipt | `occurred_at` / `recorded_at` | same |
| location | lat/lon (optional) | lat/lon |
| metadata | `details` (attempt, reason, skew info) | `details`, `idempotency_key` |

Both tables are append-only on PostgreSQL (trigger), so history cannot be rewritten through any API.

## Idempotency

Mutating courier actions **require** `Idempotency-Key` (8–100 chars). `api/idempotency.py` inserts a placeholder record in a savepoint before the effect (a concurrent duplicate blocks on the unique index), stores the response in the same transaction as the effect, and replays it (`Idempotent-Replayed: true`) for the same key + same request; a reused key with a different body is 422. If the effect fails, nothing is stored and the key can be retried. Tested on PostgreSQL with four concurrent identical requests (one applied, the rest replayed, one shipment event) and three different keys racing on one stop (one 200, two 409). Payments and portal shipment requests use the same mechanism.

## Ordering semantics

* `occurred_at` (device) and `recorded_at` (server) are stored separately; timelines order by `occurred_at`, then `recorded_at`.
* **Clock skew**: when `device_sent_at` is supplied and differs from server time by more than 120 s, `occurred_at` is shifted by the measured skew; the original values and `clock_skew_s` are kept in `details`.
* Events more than 5 minutes in the future or 7 days in the past are rejected.
* State changes are applied in server arrival order under row locks. The **sync endpoint** (`.../sync`, up to 100 actions) sorts a batch by effective `occurred_at` before applying it, so an offline phone's queue replays in real-world order; each item runs in its own savepoint and is reported as `applied`, `duplicate` or `rejected`.
* **Late events**: an `arrive` for a stop that is already completed back-fills the missing arrival time (flagged `late`) instead of failing; any other action that no longer fits the state is rejected with 409 and changes nothing. Repeated delivery attempts are counted from `delivery_failed` events.

## Proof of delivery

`delivery_proofs` (immutable, one per shipment): recipient name, relationship, explicit confirmation, delivery time, optional coordinates, notes, optional signature/photo object references. Files are uploaded via `POST .../courier/proof-files` (base64 JSON, PNG/JPEG only, magic bytes must match the declared type, ≤ 700 KB). Only metadata is stored in PostgreSQL (`stored_objects`, immutable, SHA-256). The `ObjectStorage` abstraction has `LocalDevObjectStorage` (development/test only — refused in preview/production, labelled `local_dev`) and `UnconfiguredObjectStorage` (503 "not configured"). A file can be attached only by the courier who uploaded it, only for its purpose, and only once. Staff read proofs with `shipments.view`; customers see only "received by" and time.

## Public tracking

`GET /api/v1/public/tracking/{tracking_number}` (no auth). Returns carrier name, service, status label, city-level origin/destination, expected delivery date and status events with a public label and (where derivable) city. It never returns names, emails, phones, street addresses, instructions, internal notes, courier/vehicle data, coordinates or money (asserted by tests against a key whitelist and a denylist of the seeded values). Malformed, unknown and draft numbers return the same 404; limited to 30/min per client IP and 120/h per number; `Cache-Control: no-store`, `X-Robots-Tag: noindex`.

## Live operations

`GET .../operations/live` (polling, default 20 s; no SSE/WebSocket infrastructure was added because polling meets the need): active dispatches with stop progress, delayed stops (pending > 15 min past planned arrival), couriers on duty, vehicles assigned/in use, deliveries and failed attempts today (organization timezone), late shipments, open exceptions. Exceptions are resolved with `POST .../operations/exceptions/{id}/resolve` (`dispatch.manage`).

## Rate limiting

`DatabaseRateLimiter` (default outside `APP_ENV=test`) keeps fixed-window counters in `rate_limit_buckets` with an atomic upsert in its own transaction, shared by every app instance through PostgreSQL; keys are SHA-256 hashed. `COURIER_RATE_LIMIT_BACKEND=memory` selects the per-process limiter (used by tests). Redis was not introduced: the shared PostgreSQL backend meets the requirement without new infrastructure. Client IP is the socket peer unless `COURIER_TRUSTED_PROXY_HOPS` is set.
