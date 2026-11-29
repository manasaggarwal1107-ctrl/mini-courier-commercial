# Financial Model (Phase 09)

Code: `backend/app/domain/pricing.py` (pure calculator), `backend/app/services/finance.py`, `backend/app/payments.py`, models `backend/app/db/finance.py`, migration `20261128_0008`.

> Tax handling is **configuration**, not legal advice. The software has not been reviewed for GST or any other jurisdiction's compliance.

## Money

Integer minor units (`BIGINT`) plus an ISO 4217 currency on every monetary row. No floating point anywhere in the backend calculation path (Decimal only for rounding). No currency conversion exists: customers bill in one currency and mismatched charges, payments or allocations are rejected (`currency_mismatch`). Display honours zero/three-decimal currencies.

## Records

| Table | Purpose | History rule (PostgreSQL triggers) |
|---|---|---|
| `tax_rates`, `tax_rate_components` | named components in basis points (CGST 900 + SGST 900, IGST 1800, VAT…) | new code to change rates |
| `pricing_zones`, `pricing_zone_rules` | destination zones (postal prefix > city > region > country) | — |
| `rate_cards` | service, optional customer/zone, currency, base, weight steps, per parcel, per km, volumetric divisor, minimum, fragile, insurance bps, tax rate | prices immutable via API (name/active only); create a new card |
| `shipment_charges` | pricing **snapshot**: rate card copy, weights, lines, tax breakdown, totals | only status / invoice link / void fields change |
| `document_sequences` | gap-free numbering per org, series (`INV`, `CN`) and year | row-locked increment |
| `invoices`, `invoice_lines`, `invoice_line_taxes` | invoices from real charges | issued invoices frozen except balance/status/void; lines immutable once issued; issued invoices never deleted |
| `credit_notes` | downward adjustments with proportional tax | immutable |
| `payments` | **manual** receipts (`source='manual'`) | status (void) only |
| `payment_allocations` | payment → invoice | status (reversed) only |
| `refunds` | money returned from the unapplied part of a payment | immutable |

Financial adjustments other than credit notes are made by voiding an unpaid invoice (charges are released and can be re-invoiced) or by issuing a new invoice.

## Pricing

Rate card selection: active cards for the shipment's service type; a customer-specific card beats a zone card beats the default (customer +2, zone +1). Price formula:

```
volumetric_g = ceil(L_mm × W_mm × H_mm / divisor)          (divisor in cm³/kg, default 5000)
chargeable_g = Σ max(actual_g, volumetric_g)  per parcel
weight       = ceil(max(0, chargeable − included) / step) × per_step
distance     = ceil(distance_m / 1000) × per_km            (only if per_km set; needs both addresses' coordinates)
insurance    = round_half_up(declared × insurance_bps / 10000)
subtotal     = max(minimum, base + weight + parcels × per_parcel + distance + fragile_parcels × fragile + insurance)
tax[c]       = round_half_up(subtotal × rate_bps[c] / 10000)   per component
```

A shipment is priced automatically when it becomes `created` (best effort: no matching card leaves it unpriced, never fails the shipment) or on demand (`POST /shipments/{id}/charges`, re-pricing voids the previous non-invoiced snapshot).

### Worked example (from the automated tests)

Express card: base ₹50.00, 500 g included, ₹20.00 per 500 g step, ₹15.00 fragile surcharge, GST 18 % as CGST 9 % + SGST 9 %. Parcel 2.5 kg, 30×20×10 cm, fragile.

* Volumetric: 300×200×100 / 5000 = 1,200 g < 2,500 g actual → chargeable 2,500 g.
* Weight: (2,500 − 500) / 500 = 4 steps × ₹20.00 = ₹80.00.
* Subtotal: ₹50.00 + ₹80.00 + ₹15.00 = **₹145.00** (14,500 paise).
* CGST 9 % = ₹13.05, SGST 9 % = ₹13.05 → tax ₹26.10; total **₹171.10**.

A 1 kg parcel of 60×50×40 cm has volumetric weight 24,000 g, so it is charged for 47 steps.

## Invoices

1. `POST /invoices {customer_id, charge_ids?}` creates a **draft** from the customer's uninvoiced charges (one line per charge with its tax components); the charges are reserved.
2. `POST /invoices/{id}/issue` allocates the next number (`INV-2026-00001`, row-locked; concurrent issue tested), sets issue date (organization timezone) and due date (customer terms), and freezes a billing snapshot of seller and customer.
3. Corrections: `POST /invoices/{id}/credit-notes` (amount ≤ balance, tax split proportionally, `CN-2026-00001`) or `POST /invoices/{id}/void` (only when unpaid and uncredited).
4. `GET /invoices/{id}/pdf` renders a PDF with the frozen snapshot and the compliance disclaimer.

Status: `balance = total − paid − credited` (database check); `paid` at zero balance, `partially_paid` when something was paid/credited, `issued` otherwise. Overdue = open, positive balance, due date before today in the organization timezone.

## Payments

`POST /payments` (Idempotency-Key required) records a received payment with optional allocations; `POST /payments/{id}/allocations` applies the unapplied balance later; overpayments stay unapplied; `POST /payments/{id}/refunds` returns unapplied money; `POST /payments/{id}/void` reverses allocations (not allowed after refunds). Allocations cannot exceed the payment's unapplied amount or the invoice balance.

## Gateway readiness

No gateway is integrated and no charge is ever made. `app/payments.py` defines the `PaymentProvider` contract, a tested HMAC-SHA256 webhook verifier with a replay window, and the idempotency rule (partial unique index on `(organization_id, provider, provider_reference)`); the webhook endpoint answers 404 `payment_provider_not_configured`. Enabling a provider needs owner approval, a sandbox account and secret-store credentials.

## Permissions

`billing.view` to read, `billing.manage` to change (owner, admin, finance manager). Dispatchers, couriers and viewers get 403 on all finance APIs, including PDFs. Customers see only their own issued invoices and payments through the portal.
