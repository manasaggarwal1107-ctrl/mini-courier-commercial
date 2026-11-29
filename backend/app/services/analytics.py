"""Tenant-scoped analytics and exports (Phase 10).

Every metric is defined in docs/architecture/ANALYTICS_DEFINITIONS.md with its
formula and source columns. Conventions:
* Periods are resolved in the organization's timezone (``domain.periods``); an
  incomplete period is compared with the SAME elapsed span of the previous one.
* Ratios are ``None`` (not 0) when the denominator is zero, so dashboards show
  "no data" instead of a misleading 0 %.
* Money is reported per currency (no conversion) in integer minor units, and
  billed / collected / outstanding / recognized revenue are kept separate.
* Distances are planned route distances from accepted route plans (estimated by
  the configured distance provider), never GPS-measured distance.
* Queries are aggregate SQL filtered by ``organization_id``; daily trend series
  are bucketed by local calendar day in Python over the period's rows. No
  separate analytics store or pre-aggregation exists yet (documented limitation).
"""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Callable, Optional

from sqlalchemy import and_, func, select

from ..api.framework import Ctx, Result, aware, iso, utcnow
from ..db.customers import Customer
from ..db.finance import CreditNote, Invoice, InvoiceLine, Payment, Refund, ShipmentCharge
from ..db.operations import Courier, Dispatch, DispatchAssignment, Shipment, ShipmentEvent, Vehicle
from ..db.routing import DispatchRoutePlanRoute, DispatchStop
from ..db.tracking import OperationalException
from ..domain.periods import Period, PeriodError, resolve, zone
from ..errors import ApiError

CLOSED = ("delivered", "returned", "cancelled")
DISPATCHABLE = ("created", "awaiting_pickup", "picked_up", "at_facility", "in_transit", "delivery_failed")
MAX_EXPORT_ROWS = 50_000


# --------------------------------------------------------------- helpers
def period_of(ctx: Ctx) -> Period:
    try:
        return resolve(ctx.query.get("period", "last_30_days"), ctx.organization.timezone if ctx.organization else None,
                       utcnow(), start_date=ctx.query.get("start_date"), end_date=ctx.query.get("end_date"))
    except PeriodError as exc:
        raise ApiError(422, "invalid_period", str(exc)) from None


def ratio(num: float | int, den: float | int, digits: int = 4) -> Optional[float]:
    return round(num / den, digits) if den else None


def change(current: Any, previous: Any) -> dict[str, Any]:
    if current is None or previous is None:
        return {"current": current, "previous": previous, "delta": None, "change_pct": None}
    delta = round(current - previous, 4) if isinstance(current, float) or isinstance(previous, float) else current - previous
    return {"current": current, "previous": previous, "delta": delta,
            "change_pct": round((current - previous) / previous * 100, 1) if previous else None}


def _count(ctx: Ctx, stmt) -> int:
    return int(ctx.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)


def _avg_seconds(pairs: list[tuple[Any, Any]]) -> Optional[float]:
    vals = [(aware(b) - aware(a)).total_seconds() for a, b in pairs if a is not None and b is not None and b >= a]
    return sum(vals) / len(vals) if vals else None


def _local_day(dt: datetime, tz) -> str:
    return aware(dt).astimezone(tz).date().isoformat()


def _days(p: Period) -> list[str]:
    out, d = [], p.local_start
    while d <= p.local_end:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _local_dates(p: Period, prev: bool = False) -> tuple[date, date]:
    """Inclusive local-date bounds for DATE columns (invoice issue dates, payment receipt dates)."""
    tz = zone(p.timezone)
    start, end = (p.previous_start, p.previous_end) if prev else (p.start, p.end)
    return aware(start).astimezone(tz).date(), (aware(end) - timedelta(microseconds=1)).astimezone(tz).date()


# ------------------------------------------------------------- operations
def _ops_metrics(ctx: Ctx, start: datetime, end: datetime) -> dict[str, Any]:
    org = ctx.org_id
    in_p = lambda col: and_(col >= start, col < end)  # noqa: E731
    created = _count(ctx, select(Shipment.id).where(Shipment.organization_id == org, in_p(Shipment.created_at),
                                                    Shipment.status != "draft"))
    outcome = dict(ctx.db.execute(select(ShipmentEvent.status_to, func.count()).where(
        ShipmentEvent.organization_id == org, ShipmentEvent.status_to.in_(("delivered", "delivery_failed")),
        in_p(ShipmentEvent.occurred_at)).group_by(ShipmentEvent.status_to)).all())
    delivered_ev, failed_ev = outcome.get("delivered", 0), outcome.get("delivery_failed", 0)
    delivered_rows = ctx.db.execute(select(Shipment.created_at, Shipment.picked_up_at, Shipment.delivered_at,
                                           Shipment.expected_delivery_at).where(
        Shipment.organization_id == org, Shipment.status == "delivered", in_p(Shipment.delivered_at))).all()
    with_deadline = [r for r in delivered_rows if r.expected_delivery_at is not None]
    on_time = sum(1 for r in with_deadline if aware(r.delivered_at) <= aware(r.expected_delivery_at))
    dispatch_done = ctx.db.execute(select(Dispatch.id, Dispatch.actual_departure_at, Dispatch.completed_at).where(
        Dispatch.organization_id == org, Dispatch.status == "completed", in_p(Dispatch.completed_at))).all()
    cancelled = _count(ctx, select(Dispatch.id).where(Dispatch.organization_id == org, Dispatch.status == "cancelled",
                                                      in_p(Dispatch.cancelled_at)))
    distances = [d for (d,) in ctx.db.execute(select(DispatchRoutePlanRoute.distance_m).where(
        DispatchRoutePlanRoute.organization_id == org, DispatchRoutePlanRoute.status == "accepted",
        DispatchRoutePlanRoute.dispatch_id.in_([r.id for r in dispatch_done]))).all()] if dispatch_done else []
    service = ctx.db.execute(select(DispatchStop.actual_arrival_at, DispatchStop.actual_departure_at).where(
        DispatchStop.organization_id == org, DispatchStop.actual_departure_at.is_not(None),
        DispatchStop.actual_arrival_at.is_not(None), in_p(DispatchStop.actual_departure_at))).all()
    departed = ctx.db.execute(select(Dispatch.courier_id, Dispatch.vehicle_id).where(
        Dispatch.organization_id == org, in_p(Dispatch.actual_departure_at))).all()
    active_couriers = _count(ctx, select(Courier.id).where(Courier.organization_id == org,
                                                           Courier.employment_status == "active"))
    active_vehicles = _count(ctx, select(Vehicle.id).where(Vehicle.organization_id == org, Vehicle.status != "retired"))
    avg_delivery = _avg_seconds([(r.created_at, r.delivered_at) for r in delivered_rows])
    avg_transit = _avg_seconds([(r.picked_up_at, r.delivered_at) for r in delivered_rows])
    avg_dispatch = _avg_seconds([(r.actual_departure_at, r.completed_at) for r in dispatch_done])
    avg_service = _avg_seconds([(a, b) for a, b in service])
    return {
        "total_shipments": created,
        "delivered_shipments": len(delivered_rows),
        "delivery_attempts": delivered_ev + failed_ev,
        "delivery_success_rate": ratio(delivered_ev, delivered_ev + failed_ev),
        "failed_delivery_rate": ratio(failed_ev, delivered_ev + failed_ev),
        "on_time_delivery_rate": ratio(on_time, len(with_deadline)),
        "on_time_sample": len(with_deadline),
        "avg_delivery_time_hours": round(avg_delivery / 3600, 2) if avg_delivery is not None else None,
        "avg_transit_time_hours": round(avg_transit / 3600, 2) if avg_transit is not None else None,
        "avg_dispatch_duration_minutes": round(avg_dispatch / 60, 1) if avg_dispatch is not None else None,
        "avg_route_distance_km": round(sum(distances) / len(distances) / 1000, 2) if distances else None,
        "avg_stop_service_minutes": round(avg_service / 60, 1) if avg_service is not None else None,
        "dispatches_completed": len(dispatch_done), "dispatches_cancelled": cancelled,
        "dispatch_completion_rate": ratio(len(dispatch_done), len(dispatch_done) + cancelled),
        "courier_utilization": ratio(len({c for c, _ in departed if c}), active_couriers),
        "vehicle_utilization": ratio(len({v for _, v in departed if v}), active_vehicles),
    }


def operations(ctx: Ctx) -> dict[str, Any]:
    p = period_of(ctx)
    org = ctx.org_id
    now = utcnow()
    current, previous = _ops_metrics(ctx, p.start, p.end), _ops_metrics(ctx, p.previous_start, p.previous_end)
    by_status = dict(ctx.db.execute(select(Shipment.status, func.count()).where(
        Shipment.organization_id == org, Shipment.created_at >= p.start, Shipment.created_at < p.end,
        Shipment.status != "draft").group_by(Shipment.status)).all())
    active = select(DispatchAssignment.shipment_id).where(DispatchAssignment.organization_id == org,
                                                          DispatchAssignment.status == "active")
    tz = zone(p.timezone)
    days = {d: {"date": d, "created": 0, "delivered": 0, "failed": 0} for d in _days(p)}
    for (ts,) in ctx.db.execute(select(Shipment.created_at).where(
            Shipment.organization_id == org, Shipment.created_at >= p.start, Shipment.created_at < p.end,
            Shipment.status != "draft")):
        days.get(_local_day(ts, tz), {"created": 0})["created"] += 1
    for status, ts in ctx.db.execute(select(ShipmentEvent.status_to, ShipmentEvent.occurred_at).where(
            ShipmentEvent.organization_id == org, ShipmentEvent.status_to.in_(("delivered", "delivery_failed")),
            ShipmentEvent.occurred_at >= p.start, ShipmentEvent.occurred_at < p.end)):
        key = "delivered" if status == "delivered" else "failed"
        days.get(_local_day(ts, tz), {key: 0})[key] += 1
    return {
        "period": p.as_dict(), "generated_at": iso(now),
        "kpis": {k: change(current[k], previous[k]) for k in current},
        "snapshot": {
            "unassigned_shipments": _count(ctx, select(Shipment.id).where(
                Shipment.organization_id == org, Shipment.status.in_(DISPATCHABLE), Shipment.id.not_in(active))),
            "delayed_shipments": _count(ctx, select(Shipment.id).where(
                Shipment.organization_id == org, Shipment.expected_delivery_at < now,
                Shipment.status.not_in(CLOSED + ("draft", "requested")))),
            "pending_requests": _count(ctx, select(Shipment.id).where(Shipment.organization_id == org,
                                                                      Shipment.status == "requested")),
        },
        "status_breakdown": [{"status": s, "count": n} for s, n in sorted(by_status.items(), key=lambda x: -x[1])],
        "trend": list(days.values()),
    }


# ---------------------------------------------------------------- finance
def _finance_metrics(ctx: Ctx, p: Period, prev: bool) -> dict[str, dict[str, int]]:
    org = ctx.org_id
    d0, d1 = _local_dates(p, prev)
    t0, t1 = (p.previous_start, p.previous_end) if prev else (p.start, p.end)
    out: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for cur, total, sub in ctx.db.execute(select(Invoice.currency, func.sum(Invoice.total_minor),
                                                 func.sum(Invoice.subtotal_minor)).where(
            Invoice.organization_id == org, Invoice.status.not_in(("draft", "void")),
            Invoice.issue_date >= d0, Invoice.issue_date <= d1).group_by(Invoice.currency)):
        out[cur]["billed_minor"] += int(total or 0)
        out[cur]["billed_net_minor"] += int(sub or 0)
    for cur, total in ctx.db.execute(select(CreditNote.currency, func.sum(CreditNote.total_minor)).where(
            CreditNote.organization_id == org, CreditNote.issue_date >= d0, CreditNote.issue_date <= d1)
            .group_by(CreditNote.currency)):
        out[cur]["credited_minor"] += int(total or 0)
    for cur, total in ctx.db.execute(select(Payment.currency, func.sum(Payment.amount_minor)).where(
            Payment.organization_id == org, Payment.status == "recorded", Payment.received_on >= d0,
            Payment.received_on <= d1).group_by(Payment.currency)):
        out[cur]["received_minor"] += int(total or 0)
    for cur, total in ctx.db.execute(select(Refund.currency, func.sum(Refund.amount_minor)).where(
            Refund.organization_id == org, Refund.refunded_on >= d0, Refund.refunded_on <= d1)
            .group_by(Refund.currency)):
        out[cur]["refunded_minor"] += int(total or 0)
    for cur, sub, n in ctx.db.execute(select(ShipmentCharge.currency, func.sum(ShipmentCharge.subtotal_minor),
                                             func.count()).join(
            Shipment, (Shipment.id == ShipmentCharge.shipment_id) & (Shipment.organization_id == ShipmentCharge.organization_id))
            .where(ShipmentCharge.organization_id == org, ShipmentCharge.status.in_(("active", "invoiced")),
                   Shipment.status == "delivered", Shipment.delivered_at >= t0, Shipment.delivered_at < t1)
            .group_by(ShipmentCharge.currency)):
        out[cur]["recognized_revenue_minor"] += int(sub or 0)
        out[cur]["recognized_shipments"] += int(n)
    for cur in out:
        out[cur]["collected_minor"] = out[cur]["received_minor"] - out[cur]["refunded_minor"]
    return out


def finance(ctx: Ctx) -> dict[str, Any]:
    p = period_of(ctx)
    org = ctx.org_id
    today = utcnow().astimezone(zone(p.timezone)).date()
    cur_m, prev_m = _finance_metrics(ctx, p, False), _finance_metrics(ctx, p, True)
    receivables: dict[str, dict[str, int]] = defaultdict(lambda: {"outstanding_minor": 0, "overdue_minor": 0,
                                                                  "open_invoices": 0, "overdue_invoices": 0})
    for inv in ctx.db.scalars(select(Invoice).where(Invoice.organization_id == org,
                                                    Invoice.status.in_(("issued", "partially_paid")))):
        r = receivables[inv.currency]
        r["outstanding_minor"] += inv.balance_minor
        r["open_invoices"] += 1
        if inv.due_date is not None and inv.due_date < today and inv.balance_minor > 0:
            r["overdue_minor"] += inv.balance_minor
            r["overdue_invoices"] += 1
    currencies = sorted(set(cur_m) | set(prev_m) | set(receivables))
    keys = ("billed_minor", "billed_net_minor", "credited_minor", "received_minor", "refunded_minor",
            "collected_minor", "recognized_revenue_minor")
    summary = []
    for c in currencies:
        cm, pm = cur_m.get(c, {}), prev_m.get(c, {})
        row = {"currency": c, **{k: change(cm.get(k, 0), pm.get(k, 0)) for k in keys}, **receivables[c],
               "avg_shipment_revenue_minor": (cm.get("recognized_revenue_minor", 0) // cm["recognized_shipments"])
               if cm.get("recognized_shipments") else None}
        summary.append(row)
    d0, d1 = _local_dates(p)
    trend: dict[str, dict[str, Any]] = {d: {"date": d, "billed": defaultdict(int), "collected": defaultdict(int)}
                                        for d in _days(p)}
    for day, cur, total in ctx.db.execute(select(Invoice.issue_date, Invoice.currency, func.sum(Invoice.total_minor))
                                          .where(Invoice.organization_id == org,
                                                 Invoice.status.not_in(("draft", "void")),
                                                 Invoice.issue_date >= d0, Invoice.issue_date <= d1)
                                          .group_by(Invoice.issue_date, Invoice.currency)):
        if day.isoformat() in trend:
            trend[day.isoformat()]["billed"][cur] += int(total or 0)
    for day, cur, total in ctx.db.execute(select(Payment.received_on, Payment.currency, func.sum(Payment.amount_minor))
                                          .where(Payment.organization_id == org, Payment.status == "recorded",
                                                 Payment.received_on >= d0, Payment.received_on <= d1)
                                          .group_by(Payment.received_on, Payment.currency)):
        if day.isoformat() in trend:
            trend[day.isoformat()]["collected"][cur] += int(total or 0)
    by_service = [{"service_type": s or "unspecified", "currency": c, "billed_net_minor": int(t or 0)}
                  for s, c, t in ctx.db.execute(select(InvoiceLine.service_type, Invoice.currency,
                                                       func.sum(InvoiceLine.amount_minor)).join(
                      Invoice, (Invoice.id == InvoiceLine.invoice_id) & (Invoice.organization_id == InvoiceLine.organization_id))
                      .where(Invoice.organization_id == org, Invoice.status.not_in(("draft", "void")),
                             Invoice.issue_date >= d0, Invoice.issue_date <= d1)
                      .group_by(InvoiceLine.service_type, Invoice.currency))]
    return {"period": p.as_dict(), "generated_at": iso(utcnow()), "as_of_date": today.isoformat(),
            "definitions": {"billed": "Gross total of invoices issued in the period (excludes drafts and voids)",
                            "collected": "Payments received in the period minus refunds paid in the period",
                            "outstanding": "Unpaid balance of all open invoices as of today (not period-bound)",
                            "recognized_revenue": "Pre-tax charges of shipments delivered in the period"},
            "summary": summary,
            "trend": [{"date": d["date"], "billed": dict(d["billed"]), "collected": dict(d["collected"])}
                      for d in trend.values()],
            "by_service": sorted(by_service, key=lambda r: -r["billed_net_minor"]),
            "by_customer": _customer_billing(ctx, d0, d1)}


def _customer_billing(ctx: Ctx, d0: date, d1: date, limit: int = 10) -> list[dict[str, Any]]:
    org = ctx.org_id
    billed = {(cid, cur): int(t or 0) for cid, cur, t in ctx.db.execute(
        select(Invoice.customer_id, Invoice.currency, func.sum(Invoice.total_minor)).where(
            Invoice.organization_id == org, Invoice.status.not_in(("draft", "void")), Invoice.issue_date >= d0,
            Invoice.issue_date <= d1).group_by(Invoice.customer_id, Invoice.currency))}
    collected = {(cid, cur): int(t or 0) for cid, cur, t in ctx.db.execute(
        select(Payment.customer_id, Payment.currency, func.sum(Payment.amount_minor)).where(
            Payment.organization_id == org, Payment.status == "recorded", Payment.received_on >= d0,
            Payment.received_on <= d1).group_by(Payment.customer_id, Payment.currency))}
    outstanding = {(cid, cur): int(t or 0) for cid, cur, t in ctx.db.execute(
        select(Invoice.customer_id, Invoice.currency, func.sum(Invoice.balance_minor)).where(
            Invoice.organization_id == org, Invoice.status.in_(("issued", "partially_paid")))
        .group_by(Invoice.customer_id, Invoice.currency))}
    keys = set(billed) | set(collected) | set(outstanding)
    names = {c.id: c.name for c in ctx.db.scalars(select(Customer).where(
        Customer.organization_id == org, Customer.id.in_({k[0] for k in keys})))} if keys else {}
    rows = [{"customer_id": str(cid), "customer_name": names.get(cid), "currency": cur,
             "billed_minor": billed.get((cid, cur), 0), "collected_minor": collected.get((cid, cur), 0),
             "outstanding_minor": outstanding.get((cid, cur), 0)} for cid, cur in keys]
    return sorted(rows, key=lambda r: (-r["billed_minor"], -r["outstanding_minor"]))[:limit]


# -------------------------------------------------------------- customers
def customers(ctx: Ctx) -> dict[str, Any]:
    p = period_of(ctx)
    org = ctx.org_id

    def stats(start: datetime, end: datetime) -> dict[str, Any]:
        active_ids = set(ctx.db.scalars(select(Shipment.customer_id).where(
            Shipment.organization_id == org, Shipment.customer_id.is_not(None), Shipment.created_at >= start,
            Shipment.created_at < end, Shipment.status != "draft").distinct()))
        returning = set(ctx.db.scalars(select(Shipment.customer_id).where(
            Shipment.organization_id == org, Shipment.customer_id.in_(active_ids), Shipment.created_at < start)
            .distinct())) if active_ids else set()
        new = _count(ctx, select(Customer.id).where(Customer.organization_id == org, Customer.created_at >= start,
                                                    Customer.created_at < end))
        return {"active_customers": len(active_ids), "new_customers": new, "returning_customers": len(returning)}

    cur, prev = stats(p.start, p.end), stats(p.previous_start, p.previous_end)
    volume = ctx.db.execute(select(Shipment.customer_id, func.count()).where(
        Shipment.organization_id == org, Shipment.customer_id.is_not(None), Shipment.created_at >= p.start,
        Shipment.created_at < p.end, Shipment.status != "draft").group_by(Shipment.customer_id)
        .order_by(func.count().desc()).limit(10)).all()
    outcomes: dict[Any, dict[str, int]] = defaultdict(lambda: {"delivered": 0, "failed": 0})
    for cid, status, n in ctx.db.execute(select(Shipment.customer_id, ShipmentEvent.status_to, func.count()).join(
            Shipment, (Shipment.id == ShipmentEvent.shipment_id) & (Shipment.organization_id == ShipmentEvent.organization_id))
            .where(ShipmentEvent.organization_id == org, Shipment.customer_id.is_not(None),
                   ShipmentEvent.status_to.in_(("delivered", "delivery_failed")),
                   ShipmentEvent.occurred_at >= p.start, ShipmentEvent.occurred_at < p.end)
            .group_by(Shipment.customer_id, ShipmentEvent.status_to)):
        outcomes[cid]["delivered" if status == "delivered" else "failed"] += n
    ids = {cid for cid, _ in volume} | set(outcomes)
    names = {c.id: c.name for c in ctx.db.scalars(select(Customer).where(Customer.organization_id == org,
                                                                         Customer.id.in_(ids)))} if ids else {}
    out = {"period": p.as_dict(), "kpis": {k: change(cur[k], prev[k]) for k in cur},
           "top_by_volume": [{"customer_id": str(cid), "customer_name": names.get(cid), "shipments": n,
                              "delivery_success_rate": ratio(outcomes[cid]["delivered"],
                                                             outcomes[cid]["delivered"] + outcomes[cid]["failed"])}
                             for cid, n in volume]}
    if ctx.has("billing.view"):
        d0, d1 = _local_dates(p)
        out["billing"] = _customer_billing(ctx, d0, d1)
    return out


# ------------------------------------------------------------ fleet / couriers
def fleet(ctx: Ctx) -> dict[str, Any]:
    p = period_of(ctx)
    org = ctx.org_id
    dispatches = ctx.db.scalars(select(Dispatch).where(
        Dispatch.organization_id == org, Dispatch.actual_departure_at >= p.start,
        Dispatch.actual_departure_at < p.end)).all()
    ids = [d.id for d in dispatches]
    routes = {r.dispatch_id: r for r in ctx.db.scalars(select(DispatchRoutePlanRoute).where(
        DispatchRoutePlanRoute.organization_id == org, DispatchRoutePlanRoute.dispatch_id.in_(ids),
        DispatchRoutePlanRoute.status == "accepted"))} if ids else {}
    outcome: dict[Any, dict[str, int]] = defaultdict(lambda: {"delivered": 0, "failed": 0})
    for did, status, n in ctx.db.execute(select(ShipmentEvent.dispatch_id, ShipmentEvent.status_to, func.count()).where(
            ShipmentEvent.organization_id == org, ShipmentEvent.dispatch_id.in_(ids),
            ShipmentEvent.status_to.in_(("delivered", "delivery_failed"))).group_by(
            ShipmentEvent.dispatch_id, ShipmentEvent.status_to)) if ids else []:
        outcome[did]["delivered" if status == "delivered" else "failed"] += n
    exceptions: dict[Any, int] = dict(ctx.db.execute(
        select(OperationalException.dispatch_id, func.count()).where(
            OperationalException.organization_id == org, OperationalException.dispatch_id.in_(ids))
        .group_by(OperationalException.dispatch_id)).all()) if ids else {}
    couriers = {c.id: c for c in ctx.db.scalars(select(Courier).where(Courier.organization_id == org))}
    vehicles = {v.id: v for v in ctx.db.scalars(select(Vehicle).where(Vehicle.organization_id == org))}

    def roll(key: str) -> dict[Any, dict[str, Any]]:
        acc: dict[Any, dict[str, Any]] = defaultdict(lambda: {"dispatches": 0, "completed_dispatches": 0,
                                                             "delivered": 0, "failed": 0, "planned_distance_m": 0,
                                                             "utilization": [], "exceptions": 0})
        for d in dispatches:
            rid = getattr(d, key)
            if rid is None:
                continue
            a = acc[rid]
            a["dispatches"] += 1
            a["completed_dispatches"] += d.status == "completed"
            a["delivered"] += outcome[d.id]["delivered"]
            a["failed"] += outcome[d.id]["failed"]
            a["exceptions"] += exceptions.get(d.id, 0)
            route = routes.get(d.id)
            if route is not None:
                a["planned_distance_m"] += route.distance_m
                util = (route.metrics or {}).get("utilization_pct", {})
                if util:
                    a["utilization"].append(max(util.values()))
        return acc

    def rows(acc, lookup, label):
        out = []
        for rid, a in acc.items():
            item = lookup.get(rid)
            out.append({"id": str(rid), "name": label(item) if item else None, "dispatches": a["dispatches"],
                        "completed_dispatches": a["completed_dispatches"], "deliveries_completed": a["delivered"],
                        "failed_attempts": a["failed"],
                        "delivery_success_rate": ratio(a["delivered"], a["delivered"] + a["failed"]),
                        "planned_distance_km": round(a["planned_distance_m"] / 1000, 2),
                        "avg_peak_capacity_utilization_pct": round(sum(a["utilization"]) / len(a["utilization"]), 1)
                        if a["utilization"] else None, "exceptions": a["exceptions"]})
        return sorted(out, key=lambda r: -r["deliveries_completed"])

    return {"period": p.as_dict(), "distance_basis": "planned route distance from accepted route plans "
                                                     "(estimated; no GPS telemetry is collected)",
            "couriers": rows(roll("courier_id"), couriers, lambda c: c.full_name),
            "vehicles": rows(roll("vehicle_id"), vehicles, lambda v: v.registration_number),
            "active_couriers": sum(1 for c in couriers.values() if c.employment_status == "active"),
            "active_vehicles": sum(1 for v in vehicles.values() if v.status != "retired")}


# ----------------------------------------------------------------- exports
def _safe(value: Any) -> Any:
    """Neutralise spreadsheet formula injection (=, +, -, @, tab, CR at the start of a cell)."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _csv(name: str, header: list[str], rows: list[list[Any]], p: Period) -> Result:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    for row in rows:
        writer.writerow([_safe(v) for v in row])
    stamp = f"{p.local_start.isoformat()}_{p.local_end.isoformat()}"
    return Result("text/csv; charset=utf-8", raw=buf.getvalue().encode("utf-8"),
                  headers={"Content-Disposition": f'attachment; filename="{name}-{stamp}.csv"',
                           "Cache-Control": "no-store"})


def _cap(stmt):
    return stmt.limit(MAX_EXPORT_ROWS + 1)


def _check_cap(rows: list[Any]) -> None:
    if len(rows) > MAX_EXPORT_ROWS:
        raise ApiError(413, "export_too_large", f"More than {MAX_EXPORT_ROWS} rows; choose a shorter period")


EXPORT_PERMISSIONS = {"shipments": ("analytics.view",), "deliveries": ("analytics.view",),
                      "dispatches": ("analytics.view",), "customers": ("analytics.view", "customers.view"),
                      "invoices": ("billing.view",), "payments": ("billing.view",)}


def export(ctx: Ctx) -> Result:
    report = str(ctx.path_params.get("report", ""))
    if report not in EXPORT_PERMISSIONS:
        raise ApiError(404, "report_not_found", "Unknown report")
    for perm in EXPORT_PERMISSIONS[report]:
        ctx.require(perm)
    ctx.rate_limit(f"exports:{ctx.user_id}", 60, 3600)
    p = period_of(ctx)
    org = ctx.org_id
    ctx.audit("export.downloaded", target_type="report", target_id=report, period=p.preset)
    if report == "shipments":
        rows = ctx.db.scalars(_cap(select(Shipment).where(Shipment.organization_id == org, Shipment.created_at >= p.start,
                                                          Shipment.created_at < p.end).order_by(Shipment.created_at))).unique().all()
        _check_cap(rows)
        return _csv(report, ["tracking_number", "reference", "status", "service_type", "priority", "origin",
                             "customer_id", "sender_city", "recipient_city", "created_at", "expected_delivery_at",
                             "delivered_at"],
                    [[s.tracking_number, s.reference, s.status, s.service_type, s.priority, s.origin,
                      s.customer_id, s.sender.city, s.recipient.city, iso(s.created_at), iso(s.expected_delivery_at),
                      iso(s.delivered_at)] for s in rows], p)
    if report == "deliveries":
        rows = ctx.db.execute(_cap(select(ShipmentEvent, Shipment.tracking_number).join(
            Shipment, (Shipment.id == ShipmentEvent.shipment_id) & (Shipment.organization_id == ShipmentEvent.organization_id))
            .where(ShipmentEvent.organization_id == org, ShipmentEvent.status_to.in_(("delivered", "delivery_failed")),
                   ShipmentEvent.occurred_at >= p.start, ShipmentEvent.occurred_at < p.end)
            .order_by(ShipmentEvent.occurred_at))).all()
        _check_cap(rows)
        return _csv(report, ["tracking_number", "outcome", "occurred_at", "recorded_at", "source", "dispatch_id",
                             "attempt", "reason"],
                    [[t, e.status_to, iso(e.occurred_at), iso(e.recorded_at), e.source, e.dispatch_id,
                      (e.details or {}).get("attempt"), e.description if e.status_to == "delivery_failed" else None]
                     for e, t in rows], p)
    if report == "dispatches":
        rows = ctx.db.scalars(_cap(select(Dispatch).where(Dispatch.organization_id == org,
                                                          Dispatch.created_at >= p.start, Dispatch.created_at < p.end)
                                   .order_by(Dispatch.created_at))).all()
        _check_cap(rows)
        routes = {r.dispatch_id: r for r in ctx.db.scalars(select(DispatchRoutePlanRoute).where(
            DispatchRoutePlanRoute.organization_id == org, DispatchRoutePlanRoute.status == "accepted",
            DispatchRoutePlanRoute.dispatch_id.in_([d.id for d in rows])))} if rows else {}
        return _csv(report, ["reference", "status", "courier_id", "vehicle_id", "planned_departure_at",
                             "actual_departure_at", "completed_at", "planned_distance_m", "planned_stops"],
                    [[d.reference, d.status, d.courier_id, d.vehicle_id, iso(d.planned_departure_at),
                      iso(d.actual_departure_at), iso(d.completed_at),
                      routes[d.id].distance_m if d.id in routes else None,
                      routes[d.id].stop_count if d.id in routes else None] for d in rows], p)
    if report == "customers":
        rows = ctx.db.scalars(_cap(select(Customer).where(Customer.organization_id == org).order_by(Customer.name))).all()
        _check_cap(rows)
        counts = dict(ctx.db.execute(select(Shipment.customer_id, func.count()).where(
            Shipment.organization_id == org, Shipment.created_at >= p.start, Shipment.created_at < p.end,
            Shipment.customer_id.is_not(None)).group_by(Shipment.customer_id)).all())
        return _csv(report, ["customer_code", "name", "status", "currency", "payment_terms_days",
                             "shipments_in_period", "created_at"],
                    [[c.customer_code, c.name, c.status, c.currency, c.payment_terms_days, counts.get(c.id, 0),
                      iso(c.created_at)] for c in rows], p)
    d0, d1 = _local_dates(p)
    if report == "invoices":
        rows = ctx.db.scalars(_cap(select(Invoice).where(Invoice.organization_id == org, Invoice.status != "draft",
                                                         Invoice.issue_date >= d0, Invoice.issue_date <= d1)
                                   .order_by(Invoice.issue_date, Invoice.number))).all()
        _check_cap(rows)
        return _csv(report, ["number", "status", "customer_id", "currency", "issue_date", "due_date", "subtotal_minor",
                             "tax_minor", "total_minor", "paid_minor", "credited_minor", "balance_minor"],
                    [[i.number, i.status, i.customer_id, i.currency, i.issue_date, i.due_date, i.subtotal_minor,
                      i.tax_minor, i.total_minor, i.amount_paid_minor, i.amount_credited_minor, i.balance_minor]
                     for i in rows], p)
    rows = ctx.db.scalars(_cap(select(Payment).where(Payment.organization_id == org, Payment.received_on >= d0,
                                                     Payment.received_on <= d1).order_by(Payment.received_on))).all()
    _check_cap(rows)
    return _csv(report, ["received_on", "status", "source", "method", "reference", "customer_id", "currency",
                         "amount_minor"],
                [[pm.received_on, pm.status, pm.source, pm.method, pm.reference, pm.customer_id, pm.currency,
                  pm.amount_minor] for pm in rows], p)
