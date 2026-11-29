"""Shared helpers for a dispatch's active (accepted) route.

Kept separate from ``services.routing`` so the dispatch service can invalidate a
route when assignments change by hand, without a circular import.
"""
from __future__ import annotations

import uuid
from typing import Any, Optional

from sqlalchemy import select

from ..api.framework import Ctx, iso
from ..db.operations import Dispatch, Shipment
from ..db.routing import DISPATCH_STOP_OPEN, DispatchRoutePlan, DispatchRoutePlanRoute, DispatchStop
from ..repositories.tenant import TenantRepository


def active_route(repo: TenantRepository, dispatch_id: uuid.UUID) -> Optional[DispatchRoutePlanRoute]:
    return repo.db.scalar(repo.select(DispatchRoutePlanRoute, DispatchRoutePlanRoute.dispatch_id == dispatch_id,
                                      DispatchRoutePlanRoute.status == "accepted"))


def live_stops(repo: TenantRepository, dispatch_id: uuid.UUID) -> list[DispatchStop]:
    return list(repo.db.scalars(repo.select(DispatchStop, DispatchStop.dispatch_id == dispatch_id,
                                            DispatchStop.status != "superseded").order_by(DispatchStop.sequence)))


def stop_dict(s: DispatchStop, shipment: Optional[Shipment] = None) -> dict[str, Any]:
    out = {"id": str(s.id), "sequence": s.sequence, "stop_type": s.stop_type, "status": s.status,
           "shipment_id": str(s.shipment_id), "planned_arrival_at": iso(s.planned_arrival_at),
           "planned_departure_at": iso(s.planned_departure_at), "actual_arrival_at": iso(s.actual_arrival_at),
           "actual_departure_at": iso(s.actual_departure_at), "distance_from_prev_m": s.distance_from_prev_m,
           "travel_s": s.travel_s, "service_s": s.service_s, "failure_reason": s.failure_reason,
           "version": s.version}
    if shipment is not None:
        address = shipment.sender if s.stop_type == "pickup" else shipment.recipient
        out["shipment"] = {"tracking_number": shipment.tracking_number, "status": shipment.status,
                           "priority": shipment.priority, "city": address.city}
    return out


def route_summary(repo: TenantRepository, dispatch: Dispatch) -> Optional[dict[str, Any]]:
    route = active_route(repo, dispatch.id)
    stops = live_stops(repo, dispatch.id)
    if route is None and not stops:
        return None
    shipments = {s.id: s for s in repo.get_many(Shipment, {st.shipment_id for st in stops})}
    plan = repo.get(DispatchRoutePlan, route.route_plan_id) if route else None
    return {"route_plan_id": str(plan.id) if plan else None, "plan_number": plan.plan_number if plan else None,
            "distance_m": route.distance_m if route else None, "duration_s": route.duration_s if route else None,
            "distance_provider": plan.distance_provider if plan else None,
            "stops": [stop_dict(s, shipments.get(s.shipment_id)) for s in stops],
            "completed_stops": sum(1 for s in stops if s.status in ("completed", "failed", "skipped")),
            "total_stops": len(stops)}


def invalidate_active_route(ctx: Ctx, repo: TenantRepository, dispatch: Dispatch, reason: str) -> bool:
    """Supersede the accepted route and its open stops (e.g. after a manual assignment change)."""
    route = active_route(repo, dispatch.id)
    changed = False
    for stop in repo.db.scalars(repo.select(DispatchStop, DispatchStop.dispatch_id == dispatch.id,
                                            DispatchStop.status.in_(DISPATCH_STOP_OPEN)).with_for_update()):
        stop.status = "superseded"
        stop.version += 1
        changed = True
    if route is not None:
        route.status = "superseded"
        changed = True
        repo.db.flush()
        remaining = repo.db.scalar(select(DispatchRoutePlanRoute.id).where(
            DispatchRoutePlanRoute.organization_id == repo.organization_id,
            DispatchRoutePlanRoute.route_plan_id == route.route_plan_id,
            DispatchRoutePlanRoute.status == "accepted"))
        if remaining is None:
            plan = repo.get(DispatchRoutePlan, route.route_plan_id, lock=True)
            if plan is not None and plan.status == "accepted":
                plan.status = "superseded"
        ctx.audit("route.invalidated", target_type="dispatch", target_id=dispatch.id, reason=reason,
                  route_plan_id=str(route.route_plan_id))
    return changed
