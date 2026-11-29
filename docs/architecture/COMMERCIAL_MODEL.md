# SaaS Commercial Model (Phase 15)

Implementation: `app/db/platform.py` (tables), migration `20261129_0010`, `app/services/commercial.py` (entitlements, metering, subscriptions, billing webhook), `app/services/platform_admin.py`. **No prices are approved, no payment provider is connected, nothing is ever charged.**

## Plans (concepts, configurable data — not code)

`plans` rows: code, name, monthly/annual price (NULL until approved), `price_status` (`draft`/`approved`), `limits` (metric → integer or NULL = unlimited), `features` (feature → bool), support level, public flag, ordering. Seeded concepts: Trial (not selectable), Starter, Professional, Business, Enterprise. Limits: `users`, `shipments_per_month`, `couriers`, `vehicles`, `storage_mb` (recorded, not yet enforced), `api_requests_per_day`, `ai_requests_per_month`. Features: `analytics`, `customer_portal`, `advanced_routing`, `api_access`, `webhooks`, `ai_insights`. Changing commercial terms = updating rows (owner-approved), not code.

## Subscription lifecycle

`trialing` (new organizations, 14 days) → `active` (plan chosen) ⇄ `past_due` (provider event; new work allowed for a 14-day grace period) → `suspended` / `cancelled`.

**Plan changes never delete data.** A change to a plan whose user/courier/vehicle limits are below the organization's current records is refused with 409 `downgrade_exceeds_limits`, listing each limit, the allowed value, the current count and how many to reduce; the owner reduces records deliberately and retries. Active subscriptions: upgrades apply now, downgrades are scheduled for the period end and **re-checked** then (if records grew past the target plan the downgrade is blocked, the current plan kept and `subscription.downgrade_blocked` audited). Trial and cancelled subscriptions apply a fitting plan now. `past_due` and `suspended` subscriptions cannot reactivate themselves by choosing a plan (409 `subscription_requires_payment`) — that requires a payment-provider event or a platform operator. Cancellation takes effect at period end. Period rollover (`apply_period_rollover`) runs lazily whenever entitlements are evaluated, under a row lock, so it needs no scheduler and runs exactly once; concurrent plan changes are serialised by the same lock. Over-quota monthly usage after a downgrade only blocks new usage until the period resets (returned as `warnings`). Organizations created before this wave have no subscription row and are treated as **legacy/unmetered** until the owner assigns plans.

## Entitlements (server-side)

- `require_writes` — the request pipeline blocks unsafe tenant requests (402 `subscription_inactive`) when the effective status is `trial_expired`, `grace_expired`, `suspended` or `cancelled`. Exempt: plan changes, cancellation, support grants, closure/export requests, leaving, revoking members/invitations/API keys, disabling webhooks, recording payments of existing invoices. **Reads are never gated** and the data export keeps working.
- `require_feature` — route optimisation (`advanced_routing`), customer-portal invitations, API keys and API-key requests (`api_access`), webhooks, AI insights.
- `check_limit` — shipments (staff, bulk, portal requests), invitations (`users`), couriers, vehicles, AI requests, API requests.
- UI: Plan & usage shows usage meters, 80 % warnings and exceeded states; hiding controls is cosmetic only.

## Usage metering

`usage_records` (RLS): `event` rows are unique per (organization, metric, dedupe key) — shipments use `shipment:<id>`, AI calls `ai:<audit id>`, webhooks `<event>:<endpoint>` — so idempotent replays never count twice; `counter` rows aggregate `api_requests` per day. Totals per period come from sums (`usage_total`).

## Billing readiness

`SandboxBillingProvider` signs events exactly like a provider would; `/api/v1/webhooks/billing/sandbox` verifies the HMAC over the raw body with a 5-minute window, applies `subscription.activated`, `invoice.paid`, `invoice.payment_failed`, `subscription.suspended`, `subscription.cancelled` once per event id (`billing_events`), and is refused in production. A real provider (e.g. Stripe, Razorpay, Paddle) requires owner selection, a sandbox account, an adapter mapping its events onto these five, and checkout/portal UI.

## Organization and platform administration

Organization: profile, members, invitations, roles (existing); subscription & usage; API keys; webhooks; audit log; data export (JSON of shipments, customers, couriers, vehicles, invoices); account-closure and full-export requests (recorded for operator processing — nothing is deleted automatically); support-access grants (1-168 h, revocable).
Platform: organization overview with plan/status/usage aggregates (SECURITY DEFINER function, no business content), security-event review, service metrics, subscription status changes, organization status changes, and read-only support view of a minimal shipment list **only while the organization's grant is active**, audit-logged in the organization's own trail.
