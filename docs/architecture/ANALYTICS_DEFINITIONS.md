# Analytics Definitions (Phase 10)

Code: `backend/app/services/analytics.py`, periods `backend/app/domain/periods.py`. All endpoints are organization-scoped (`/api/v1/organizations/{org}/analytics/...`), computed on demand with aggregate SQL; daily series are bucketed by **local** calendar day. No separate analytics store or pre-aggregation (documented limitation; revisit with measured load).

## Periods

`period` = `today`, `yesterday`, `last_7_days`, `last_30_days`, `this_month`, `previous_month`, `custom` (`start_date`, `end_date`, ≤ 366 days). Boundaries are local midnights in the organization's IANA timezone (DST-correct), as half-open UTC intervals `[start, end)`. If the period is still in progress it is truncated at *now* and compared with the **same elapsed span** of the previous period (e.g. 1–10 March vs 1–10 February), never with a whole period. Comparison returns `current`, `previous`, `delta`, `change_pct` (null when previous is 0 or data is missing).

Ratios are **null** when the denominator is zero ("No data" in the UI), never 0 %.

## Operational KPIs (`/analytics/operations`)

| KPI | Definition | Source |
|---|---|---|
| Total shipments | count of shipments created in P, excluding drafts | `shipments.created_at` |
| Shipments by status | current status of those shipments | `shipments.status` |
| Delivered shipments | shipments with `delivered_at` in P | `shipments.delivered_at` |
| Delivery attempts | D + F, where D/F = status events to `delivered` / `delivery_failed` with `occurred_at` in P | `shipment_events` |
| Delivery success rate | D / (D + F) | idem |
| Failed delivery rate | F / (D + F) | idem |
| On-time delivery rate | delivered in P with `delivered_at ≤ expected_delivery_at` / delivered in P that had an `expected_delivery_at` (sample size reported) | `shipments` |
| Avg delivery time (h) | mean(`delivered_at − created_at`) for deliveries in P | `shipments` |
| Avg transit time (h) | mean(`delivered_at − picked_up_at`) | `shipments` |
| Avg dispatch duration (min) | mean(`completed_at − actual_departure_at`) of dispatches completed in P | `dispatches` |
| Avg route distance (km) | mean planned distance of the accepted routes of dispatches completed in P (estimated, not GPS) | `dispatch_route_plan_routes` |
| Avg stop service (min) | mean(`actual_departure_at − actual_arrival_at`) of stops departed in P | `dispatch_stops` |
| Dispatch completion rate | completed / (completed + cancelled), by completion/cancellation time in P | `dispatches` |
| Courier utilization | distinct couriers on dispatches departed in P / active couriers | `dispatches`, `couriers` |
| Vehicle utilization | distinct vehicles on dispatches departed in P / non-retired vehicles | `dispatches`, `vehicles` |
| Unassigned shipments (now) | dispatchable statuses without an active assignment | snapshot |
| Delayed shipments (now) | `expected_delivery_at < now` and not delivered/returned/cancelled/draft/requested | snapshot |

## Financial KPIs (`/analytics/finance`, needs `billing.view`)

Reported **per currency**; never converted or summed across currencies.

| KPI | Definition |
|---|---|
| Billed | Σ `total_minor` of invoices issued in P (issue date, local), excluding drafts and voids — invoiced revenue incl. tax |
| Billed net | same, pre-tax subtotal |
| Credited | Σ credit notes issued in P |
| Collected | Σ payments received in P (`received_on`, status recorded) − Σ refunds paid in P — **cash**, may include unapplied money |
| Outstanding receivables | Σ balance of issued/partially-paid invoices **as of today** (not period-bound) |
| Overdue | the part of outstanding whose due date is before today |
| Recognized revenue | Σ pre-tax subtotal of live shipment charges whose shipment was **delivered** in P (delivery-based recognition) |
| Average shipment revenue | recognized revenue / number of those shipments |
| Revenue by service | Σ invoice line net amounts by service type, invoices issued in P |
| Revenue by customer | billed, collected and outstanding per customer (top 10) |
| Trend | daily billed (issue date) and received (receipt date) |

Billed ≠ collected ≠ recognized: the dashboard labels each and never calls billed amounts cash.

## Customer analytics (`/analytics/customers`)

Active customers = distinct customers with ≥ 1 non-draft shipment created in P; new = customers created in P; returning = active in P and with a shipment created before P; volume by customer (top 10) with delivery success (D/(D+F) per customer); billing summary only for callers with `billing.view`.

## Courier and fleet analytics (`/analytics/fleet`)

Per courier and per vehicle, over dispatches **departed** in P: dispatches, completed dispatches, successful deliveries and failed attempts recorded on those dispatches, success rate, planned route distance (sum of accepted route distances — estimated, no GPS telemetry exists), average peak capacity utilisation of their accepted routes, operational exceptions.

## Exports (`/exports/{report}?period=…`)

CSV for `shipments`, `deliveries`, `dispatches` (`analytics.view`), `customers` (+ `customers.view`), `invoices`, `payments` (`billing.view`). Same tenant filter as the screens, 50,000-row cap (413 above), 60 exports/hour per user, audit-logged, and cells starting with `= + - @ TAB CR` are prefixed with `'` against spreadsheet formula injection.
