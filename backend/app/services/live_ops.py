"""Live dispatch and delivery operations board (Phase 07).

Every figure is a tenant-scoped query over current rows; the frontend polls this
endpoint (default every 20 s). "Today" is the organization's local calendar day.
A stop is DELAYED when it is still pending/arrived more than 15 minutes after its
planned arrival; a shipment is LATE when its expected delivery time has passed
and it is not delivered, returned or cancelled.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from ..api.framework import Ctx, aware, iso, page_params, paged, utcnow
from ..db.operations import Courier, Dispatch, Shipment, ShipmentEvent, Vehicle
from ..db.routing import DispatchStop
from ..db.tracking import DispatchEvent, OperationalException
from ..domain.periods import local_day_start
from ..errors import ApiError
from ..repositories.tenant import TenantRepository
from ..schemas.tracking import ResolveException

DELAY_GRACE = timedelta(minutes=15)
ACTIVE = ("assigned", "ready", "in_progress")
CLOSED_SHIPMENT = ("delivered", "returned", "cancelled", "draft", "requested")


def _count(ctx: Ctx, stmt) -> int:
    return int(ctx.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)


def exception_dict(e: OperationalException, tracking: str | None = None, reference: str | None = None) -> dict[str, Any]:
    return {"id": str(e.id), "exception_type": e.exception_type, "severity": e.severity, "status": e.status,
            "description": e.description, "created_at": iso(e.created_at), "resolved_at": iso(e.resolved_at),
            "resolution_note": e.resolution_note, "shipment_id": str(e.shipment_id) if e.shipment_id else None,
            "tracking_number": tracking, "dispatch_id": str(e.dispatch_id) if e.dispatch_id else None,
            "dispatch_reference": reference}


def live_board(ctx: Ctx) -> dict[str, Any]:
    org = ctx.org_id
    repo = TenantRepository(ctx.db, org)
    now = utcnow()
    day_start = local_day_start(now, ctx.organization.timezone if ctx.organization else None)
    dispatches = ctx.db.scalars(repo.select(Dispatch, Dispatch.status.in_(ACTIVE))
                                .order_by(Dispatch.planned_departure_at.asc().nulls_last())).all()
    ids = [d.id for d in dispatches]
    stops = ctx.db.scalars(repo.select(DispatchStop, DispatchStop.dispatch_id.in_(ids),
                                       DispatchStop.status != "superseded")).all() if ids else []
    couriers = {c.id: c for c in repo.get_many(Courier, {d.courier_id for d in dispatches if d.courier_id})}
    vehicles = {v.id: v for v in repo.get_many(Vehicle, {d.vehicle_id for d in dispatches if d.vehicle_id})}
    last_event = dict(ctx.db.execute(select(DispatchEvent.dispatch_id, func.max(DispatchEvent.occurred_at)).where(
        DispatchEvent.organization_id == org, DispatchEvent.dispatch_id.in_(ids))
        .group_by(DispatchEvent.dispatch_id)).all()) if ids else {}
    board = []
    pending_total = delayed_total = 0
    for d in dispatches:
        mine = sorted((s for s in stops if s.dispatch_id == d.id), key=lambda s: s.sequence)
        open_stops = [s for s in mine if s.status in ("pending", "arrived")]
        delayed = [s for s in open_stops if aware(s.planned_arrival_at) + DELAY_GRACE < now]
        pending_total += len(open_stops)
        delayed_total += len(delayed) if d.status == "in_progress" else 0
        nxt = open_stops[0] if open_stops else None
        c, v = couriers.get(d.courier_id), vehicles.get(d.vehicle_id)
        board.append({
            "id": str(d.id), "reference": d.reference, "status": d.status,
            "planned_departure_at": iso(d.planned_departure_at), "actual_departure_at": iso(d.actual_departure_at),
            "courier": {"id": str(c.id), "full_name": c.full_name, "availability": c.availability} if c else None,
            "vehicle": {"id": str(v.id), "registration_number": v.registration_number} if v else None,
            "stops_total": len(mine), "stops_completed": sum(1 for s in mine if s.status == "completed"),
            "stops_failed": sum(1 for s in mine if s.status == "failed"),
            "stops_pending": len(open_stops), "stops_delayed": len(delayed) if d.status == "in_progress" else 0,
            "has_route": bool(mine),
            "next_stop": {"sequence": nxt.sequence, "stop_type": nxt.stop_type,
                          "planned_arrival_at": iso(nxt.planned_arrival_at)} if nxt else None,
            "last_event_at": iso(last_event.get(d.id))})
    delivered_today = _count(ctx, select(ShipmentEvent.id).where(
        ShipmentEvent.organization_id == org, ShipmentEvent.status_to == "delivered",
        ShipmentEvent.occurred_at >= day_start))
    failed_today = _count(ctx, select(ShipmentEvent.id).where(
        ShipmentEvent.organization_id == org, ShipmentEvent.status_to == "delivery_failed",
        ShipmentEvent.occurred_at >= day_start))
    late = _count(ctx, select(Shipment.id).where(
        Shipment.organization_id == org, Shipment.expected_delivery_at < now,
        Shipment.status.not_in(CLOSED_SHIPMENT)))
    exceptions = ctx.db.scalars(repo.select(OperationalException, OperationalException.status == "open")
                                .order_by(OperationalException.created_at.desc()).limit(20)).all()
    open_exceptions = _count(ctx, repo.select(OperationalException, OperationalException.status == "open"))
    tracking = {s.id: s.tracking_number for s in repo.get_many(Shipment, {e.shipment_id for e in exceptions if e.shipment_id})}
    refs = {d.id: d.reference for d in repo.get_many(Dispatch, {e.dispatch_id for e in exceptions if e.dispatch_id})}
    return {
        "generated_at": iso(now), "day_start": iso(day_start), "poll_interval_s": 20,
        "counters": {
            "active_dispatches": len(dispatches),
            "in_progress_dispatches": sum(1 for d in dispatches if d.status == "in_progress"),
            "couriers_on_duty": _count(ctx, repo.select(Courier, Courier.availability == "on_duty")),
            "vehicles_in_use": _count(ctx, repo.select(Vehicle, Vehicle.availability == "in_use")),
            "vehicles_assigned": _count(ctx, repo.select(Vehicle, Vehicle.availability.in_(("assigned", "in_use")))),
            "stops_pending": pending_total, "stops_delayed": delayed_total,
            "deliveries_completed_today": delivered_today, "failed_attempts_today": failed_today,
            "late_shipments": late, "open_exceptions": open_exceptions,
        },
        "dispatches": board,
        "exceptions": [exception_dict(e, tracking.get(e.shipment_id), refs.get(e.dispatch_id)) for e in exceptions],
    }


def list_exceptions(ctx: Ctx) -> dict[str, Any]:
    limit, offset = page_params(ctx)
    repo = TenantRepository(ctx.db, ctx.org_id)
    stmt = repo.select(OperationalException)
    if ctx.query.get("status") in ("open", "resolved"):
        stmt = stmt.where(OperationalException.status == ctx.query["status"])
    total = repo.count(stmt)
    rows = ctx.db.scalars(stmt.order_by(OperationalException.created_at.desc()).limit(limit).offset(offset)).all()
    tracking = {s.id: s.tracking_number for s in repo.get_many(Shipment, {e.shipment_id for e in rows if e.shipment_id})}
    refs = {d.id: d.reference for d in repo.get_many(Dispatch, {e.dispatch_id for e in rows if e.dispatch_id})}
    return paged([exception_dict(e, tracking.get(e.shipment_id), refs.get(e.dispatch_id)) for e in rows],
                 total, limit, offset)


def resolve_exception(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(ResolveException)
    repo = TenantRepository(ctx.db, ctx.org_id)
    exc = repo.require(OperationalException, ctx.path_uuid("exception_id"), "exception", lock=True)
    if exc.status == "resolved":
        raise ApiError(409, "already_resolved", "This exception is already resolved")
    exc.status, exc.resolved_at, exc.resolved_by_user_id, exc.resolution_note = "resolved", utcnow(), ctx.user_id, req.note
    ctx.audit("exception.resolved", target_type="exception", target_id=exc.id)
    return exception_dict(exc)
