# Customer Portal (Phase 08)

Code: `backend/app/services/customers.py` (staff side), `backend/app/services/portal.py` (portal API), `frontend/src/pages/Portal.tsx`, `frontend/src/pages/Customers.tsx`.

## Identity model

* `customers` — a business customer of ONE courier organization (code, name, type, contact, tax id, billing address, billing currency, payment terms, status, version).
* `customer_accounts` — grants a login (`users`) portal access to one customer in one organization, with role `customer_admin` or `customer_user`, status and notification preferences. A user can hold customer accounts with several organizations (one per organization).
* `customer_invitations` — single-use, 7-day, email-bound tokens (only the SHA-256 is stored). Only when the server has no mailer at all (development/test without SMTP; production refuses to start without SMTP) is the one-time link shown to the inviting staff member, once; when an email is sent (or written to the development outbox) the token is never returned in the API response. Delivery status is reported honestly (`email_delivery: sent | dev_outbox | failed | not_configured`).

Authentication reuses the Wave 1 login (Argon2id, cookies, CSRF). Staff memberships and customer accounts are **separate grants**: a membership never gives portal access, and a customer account never gives any staff permission.

## Authorization boundary

Portal routes are `/api/v1/portal/{org_id}/...`. `resolve_portal` derives context only from an active customer account of the signed-in user whose customer and organization are active, and sets **no staff permissions**. Every query filters by `organization_id` **and** `customer_id`; other customers' records are indistinguishable from missing ones.

| Customers may | Customers may not |
|---|---|
| view their own shipments, tracking (public labels, city level), delivery confirmation | view another customer's shipments, invoices or payments |
| request shipments (status `requested`, idempotent, 60/h) | set `customer_id`, `status` or other server fields (422) |
| cancel their own `requested` shipments; request cancellation of booked ones | modify dispatches, couriers, internal statuses |
| view and download their own issued invoices (PDF) and payment history | see drafts, internal invoice notes, internal event descriptions |
| update contact details (`customer_admin` only) and their notification preference | access organization administration or staff APIs |

## Shipment request lifecycle

`requested` (new status) → staff approve (`created`, permission `shipments.update`, which also creates the pricing snapshot) or decline (`cancelled`). A customer can cancel a `requested` shipment directly. For `created`/`awaiting_pickup` shipments not on an active dispatch the customer can only **request** cancellation (`cancellation_requested_at` + reason, shown to staff and filterable with `?cancellation_requested=true`).

## Notifications

Every shipment status transition of a customer-owned shipment enqueues a deduplicated `background_jobs` row in the same transaction. `scripts/run_worker.py` processes jobs (`FOR UPDATE SKIP LOCKED`, exponential backoff, attempts and last error kept) strictly inside the job's organization: a payload pointing at another organization's shipment fails as "not found" (tested). Without SMTP the job ends `skipped` with reason `email_not_configured`; nothing is claimed as sent.

## UI

Distinct portal shell (own header and navigation): Overview, Shipments (list, request, detail with timeline and cancellation), Invoices (list, detail, PDF), Payments, Account. Users with both staff and customer access can switch between workspace and portal. Invitation acceptance: `#/portal-invite?token=…`. Public tracking: `#/track/<number>`.
