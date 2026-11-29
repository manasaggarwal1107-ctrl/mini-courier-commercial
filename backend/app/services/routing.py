"""Dispatch route optimisation service (Phase 06).

Builds an optimisation problem from REAL dispatch assignments (plus optional
unassigned shipments), runs the heuristic engine in ``app.routing.engine``,
stores the result as an immutable, numbered route plan, and applies an accepted
plan to dispatch assignments and operational ``dispatch_stops``.

Nothing here invents data: shipments without coordinates are reported as
unroutable; distances are labelled with the provider that estimated them.
"""
from __future__ import annotations

import math
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import func, select

from ..api.framework import Ctx, Result, aware, iso, page_params, paged, utcnow
from ..db.identity import Organization
from ..db.operations import Courier, Dispatch, DispatchAssignment, Shipment, ShipmentParcel, Vehicle
from ..db.routing import (Depot, DispatchRoutePlan, DispatchRoutePlanRoute, DispatchRoutePlanStop, DispatchStop)
from ..domain.lifecycle import DISPATCH_EDITABLE, SHIPMENT_DISPATCHABLE, ShipmentStatus
from ..errors import ApiError
from ..repositories.tenant import TenantRepository
from ..routing.engine import REASON_TEXT, Job, Problem, Stop, Vehicle as VehicleSpec, evaluate, optimize
from ..routing.geo import DEFAULT_SPEED_KMH, Point, distance_provider
from ..schemas.routing import (MAX_RUN_SHIPMENTS, DepotIn, DepotUpdate, PlanDecision, ReoptimizeRequest,
                               RoutePlanCreate)
from .dispatch import _active_shipment_ids, _enforce_capacity, _load_summary, dispatch_detail
from .route_state import active_route, invalidate_active_route
from .shipments import record_event

TIME_BUDGET_S = 4.0
NEEDS_PICKUP = {ShipmentStatus.CREATED.value, ShipmentStatus.AWAITING_PICKUP.value}


def _repo(ctx: Ctx) -> TenantRepository:
    return TenantRepository(ctx.db, ctx.org_id)


# ------------------------------------------------------------------- depots
def depot_dict(d: Depot) -> dict[str, Any]:
    return {"id": str(d.id), "name": d.name, "line1": d.line1, "city": d.city, "region": d.region,
            "postal_code": d.postal_code, "country_code": d.country_code, "latitude": float(d.latitude),
            "longitude": float(d.longitude), "active": d.active, "updated_at": iso(d.updated_at)}


def list_depots(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    rows = ctx.db.scalars(repo.select(Depot).order_by(Depot.name)).all()
    return {"items": [depot_dict(d) for d in rows]}


def create_depot(ctx: Ctx) -> Result:
    req = ctx.body(DepotIn)
    repo = _repo(ctx)
    if ctx.db.scalar(repo.select(Depot, Depot.name == req.name)) is not None:
        raise ApiError(409, "depot_name_taken", "A depot with this name already exists")
    depot = repo.add(Depot(id=uuid.uuid4(), **req.model_dump()))
    ctx.db.flush()
    ctx.audit("depot.created", target_type="depot", target_id=depot.id)
    return Result(depot_dict(depot), 201)


def update_depot(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(DepotUpdate)
    repo = _repo(ctx)
    depot = repo.require(Depot, ctx.path_uuid("depot_id"), "depot", lock=True)
    fields = req.model_dump(exclude_unset=True)
    for key, value in fields.items():
        if value is None and key not in {"region", "postal_code"}:
            continue
        setattr(depot, key, value)
    ctx.db.flush()
    ctx.audit("depot.updated", target_type="depot", target_id=depot.id, fields=sorted(fields))
    return depot_dict(depot)


# ------------------------------------------------------------ problem build
def _parcel_stats(repo: TenantRepository, shipment_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
    stats: dict[uuid.UUID, dict[str, Any]] = {}
    if not shipment_ids:
        return stats
    for p in repo.db.scalars(repo.select(ShipmentParcel, ShipmentParcel.shipment_id.in_(shipment_ids))):
        s = stats.setdefault(p.shipment_id, {"weight_g": 0, "volume_cm3": 0, "parcels": 0, "heaviest_g": 0,
                                             "longest_mm": 0})
        s["weight_g"] += p.weight_g
        s["parcels"] += 1
        s["heaviest_g"] = max(s["heaviest_g"], p.weight_g)
        if p.length_mm and p.width_mm and p.height_mm:
            if s["volume_cm3"] is not None:
                s["volume_cm3"] += math.ceil(p.length_mm * p.width_mm * p.height_mm / 1000)
            s["longest_mm"] = max(s["longest_mm"], p.length_mm, p.width_mm, p.height_mm)
        else:
            s["volume_cm3"] = None
    return stats


def _offset(when: Optional[datetime], start: datetime) -> Optional[int]:
    if when is None:
        return None
    return int((aware(when) - start).total_seconds())


def _vehicle_spec(dispatch: Dispatch, vehicle: Vehicle, start: datetime, max_route_minutes: Optional[int]) -> VehicleSpec:
    weight = volume = parcels = None
    value = Decimal(vehicle.capacity_value)
    if vehicle.capacity_unit == "kg":
        weight = int(value * 1000)
    elif vehicle.capacity_unit == "m3":
        volume = int(value * 1_000_000)
    else:
        parcels = int(value)
    if vehicle.volume_capacity_m3 is not None:
        v2 = int(Decimal(vehicle.volume_capacity_m3) * 1_000_000)
        volume = v2 if volume is None else min(volume, v2)
    if vehicle.parcel_capacity is not None:
        parcels = vehicle.parcel_capacity if parcels is None else min(parcels, vehicle.parcel_capacity)
    speed_kmh = float(vehicle.average_speed_kmh) if vehicle.average_speed_kmh else DEFAULT_SPEED_KMH.get(
        vehicle.vehicle_type, 20)
    minutes = max_route_minutes or vehicle.max_route_minutes
    start_s = max(0, _offset(dispatch.planned_departure_at, start) or 0)
    return VehicleSpec(id=str(dispatch.id), label=f"{dispatch.reference} / {vehicle.registration_number}",
                       start_s=start_s, speed_mps=speed_kmh / 3.6, capacity_weight_g=weight,
                       capacity_volume_cm3=volume, capacity_parcels=parcels,
                       max_duration_s=minutes * 60 if minutes else None,
                       max_parcel_weight_g=vehicle.max_parcel_weight_g,
                       max_parcel_length_mm=vehicle.max_parcel_length_mm)


def _job(s: Shipment, stats: dict[str, Any], start: datetime, pickup_s: int, delivery_s: int) -> Job:
    r = s.recipient
    delivery_latest = s.delivery_window_end or s.expected_delivery_at
    delivery = Stop(str(s.id), "delivery", Point(float(r.latitude), float(r.longitude)), delivery_s,
                    _offset(s.delivery_window_start, start), _offset(delivery_latest, start), r.city)
    pickup = None
    if s.status in NEEDS_PICKUP:
        snd = s.sender
        pickup = Stop(str(s.id), "pickup", Point(float(snd.latitude), float(snd.longitude)), pickup_s,
                      _offset(s.pickup_window_start, start), _offset(s.pickup_window_end, start), snd.city)
    return Job(id=str(s.id), reference=s.tracking_number, delivery=delivery, pickup=pickup, priority=s.priority,
               weight_g=stats["weight_g"], volume_cm3=stats["volume_cm3"], parcels=stats["parcels"],
               heaviest_parcel_g=stats["heaviest_g"], longest_parcel_mm=stats["longest_mm"] or None)


def _unroutable_reason(s: Shipment, stats: Optional[dict[str, Any]]) -> Optional[tuple[str, str]]:
    if not stats:
        return "no_parcels", "The shipment has no parcels"
    if s.recipient.latitude is None:
        return "no_coordinates", "Recipient address has no coordinates; add trusted coordinates (no geocoding provider is configured)"
    if s.status in NEEDS_PICKUP and s.sender.latitude is None:
        return "no_coordinates", "Sender (pickup) address has no coordinates; add trusted coordinates (no geocoding provider is configured)"
    return None


def _run(ctx: Ctx, repo: TenantRepository, *, dispatch_ids: list[uuid.UUID], extra_ids: list[uuid.UUID],
         depot_id: uuid.UUID, method: str, start_at: Optional[datetime], pickup_minutes: int,
         delivery_minutes: int, max_route_minutes: Optional[int], note: Optional[str],
         parent: Optional[DispatchRoutePlan]) -> DispatchRoutePlan:
    depot = repo.require(Depot, depot_id, "depot")
    if not depot.active:
        raise ApiError(409, "depot_inactive", f"Depot {depot.name} is inactive")
    dispatch_ids = list(dict.fromkeys(dispatch_ids))
    dispatches = repo.get_many(Dispatch, dispatch_ids)
    if len(dispatches) != len(dispatch_ids):
        raise ApiError(404, "dispatch_not_found", "One or more dispatches were not found")
    warnings: list[dict[str, Any]] = []
    problems = []
    usable: list[tuple[Dispatch, Vehicle, Courier]] = []
    for d in sorted(dispatches, key=lambda x: x.reference):
        if d.status not in DISPATCH_EDITABLE:
            problems.append(f"{d.reference} is {d.status.replace('_', ' ')} and can no longer be re-planned")
            continue
        if d.courier_id is None or d.vehicle_id is None:
            problems.append(f"{d.reference} needs both a courier and a vehicle before it can be routed")
            continue
        vehicle = repo.require(Vehicle, d.vehicle_id, "vehicle")
        courier = repo.require(Courier, d.courier_id, "courier")
        if vehicle.status != "active":
            warnings.append({"code": "vehicle_inactive", "dispatch": d.reference,
                             "message": f"Vehicle {vehicle.registration_number} is {vehicle.status}; dispatch excluded"})
            continue
        own = d.status in {"assigned", "ready"} and courier.availability == "assigned"
        if courier.employment_status != "active" or not (courier.availability == "available" or own):
            warnings.append({"code": "courier_unavailable", "dispatch": d.reference,
                             "message": f"{courier.full_name} is {courier.availability.replace('_', ' ')}; dispatch excluded"})
            continue
        usable.append((d, vehicle, courier))
    if problems:
        raise ApiError(409, "dispatch_not_routable", "; ".join(problems), {"problems": problems})
    if not usable:
        raise ApiError(409, "no_routable_dispatches", "No dispatch in this request has an available courier and "
                                                      "active vehicle", {"warnings": warnings})
    usable_ids = [d.id for d, _, _ in usable]
    assigned_ids = list(ctx.db.scalars(select(DispatchAssignment.shipment_id).where(
        DispatchAssignment.organization_id == ctx.org_id, DispatchAssignment.dispatch_id.in_(usable_ids),
        DispatchAssignment.status == "active")))
    extra_ids = [i for i in dict.fromkeys(extra_ids) if i not in set(assigned_ids)]
    extras = repo.get_many(Shipment, extra_ids)
    if len(extras) != len(extra_ids):
        raise ApiError(404, "shipment_not_found", "One or more shipments were not found")
    bad = [s.tracking_number for s in extras if s.status not in SHIPMENT_DISPATCHABLE]
    if bad:
        raise ApiError(409, "shipment_not_dispatchable", "Only submitted, undelivered shipments can be planned",
                       {"tracking_numbers": bad})
    elsewhere = list(ctx.db.scalars(select(Shipment.tracking_number).join(
        DispatchAssignment, (DispatchAssignment.shipment_id == Shipment.id)
        & (DispatchAssignment.organization_id == Shipment.organization_id)).where(
        DispatchAssignment.organization_id == ctx.org_id, DispatchAssignment.status == "active",
        DispatchAssignment.shipment_id.in_(extra_ids))))
    if elsewhere:
        raise ApiError(409, "shipment_already_assigned", "Some shipments are on a dispatch outside this run",
                       {"tracking_numbers": sorted(elsewhere)})
    shipments = repo.get_many(Shipment, assigned_ids) + extras
    if len(shipments) > MAX_RUN_SHIPMENTS:
        raise ApiError(422, "too_many_shipments", f"A run can plan at most {MAX_RUN_SHIPMENTS} shipments")
    if not shipments:
        raise ApiError(409, "no_shipments", "There are no shipments to plan: assign shipments to the dispatches or "
                                            "include unassigned shipments")
    start = start_at or min((aware(d.planned_departure_at) for d, _, _ in usable if d.planned_departure_at),
                            default=None) or utcnow().replace(second=0, microsecond=0) + timedelta(minutes=1)
    stats = _parcel_stats(repo, [s.id for s in shipments])
    by_id = {str(s.id): s for s in shipments}
    unroutable: list[dict[str, Any]] = []
    jobs: list[Job] = []
    for s in sorted(shipments, key=lambda x: x.tracking_number):
        problem_reason = _unroutable_reason(s, stats.get(s.id))
        if problem_reason:
            unroutable.append({"shipment_id": str(s.id), "tracking_number": s.tracking_number,
                               "reason_code": problem_reason[0], "reason": problem_reason[1]})
        else:
            jobs.append(_job(s, stats[s.id], start, pickup_minutes * 60, delivery_minutes * 60))
    specs = [_vehicle_spec(d, v, start, max_route_minutes) for d, v, _ in usable]
    provider = distance_provider()
    depot_point = Point(float(depot.latitude), float(depot.longitude))
    if jobs:
        problem = Problem(depot_point, jobs, specs, provider)
        result = optimize(problem, method, time_budget_s=TIME_BUDGET_S)
        routes, engine_unassigned = result.solution.routes, result.unassigned
        metrics, baseline, comparison = result.metrics, result.baseline, result.comparison
        method_used, execution_ms = result.solution.method, result.execution_ms
        candidates = result.candidates
    else:
        problem = None
        routes, engine_unassigned, metrics, baseline, comparison = {sp.id: [] for sp in specs}, {}, {}, None, None
        method_used, execution_ms, candidates = "none", 0, []
        metrics = {"assigned_shipments": 0, "total_distance_m": 0, "total_duration_s": 0, "route_count": 0,
                   "vehicles": len(specs), "capacity_utilization_pct": {}, "routes": {}}
    for job_id, code in sorted(engine_unassigned.items()):
        unroutable.append({"shipment_id": job_id, "tracking_number": by_id[job_id].tracking_number,
                           "reason_code": code, "reason": REASON_TEXT.get(code, code)})
    total = len(shipments)
    assigned = metrics.get("assigned_shipments", 0)
    metrics = {**metrics, "input_shipments": total, "unassigned_shipments": total - assigned,
               "feasibility": "feasible" if assigned == total else ("partial" if assigned else "infeasible"),
               "candidates": candidates}
    if baseline is not None:
        baseline = {**baseline, "input_shipments": total, "unassigned_shipments": total - baseline["assigned_shipments"]}
    if any(u["reason_code"] == "no_coordinates" for u in unroutable):
        warnings.append({"code": "missing_coordinates", "message": "Some shipments have no coordinates. Add trusted "
                         "coordinates to their addresses; no geocoding provider is configured."})
    warnings.append({"code": "estimated_distances", "message": provider.description})

    ctx.db.execute(select(Organization.id).where(Organization.id == ctx.org_id).with_for_update())
    number = (ctx.db.scalar(select(func.max(DispatchRoutePlan.plan_number)).where(
        DispatchRoutePlan.organization_id == ctx.org_id)) or 0) + 1
    now = utcnow()
    plan = repo.add(DispatchRoutePlan(
        id=uuid.uuid4(), plan_number=number, parent_plan_id=parent.id if parent else None, depot_id=depot.id,
        status="proposed", method_requested=method, method_used=method_used, distance_provider=provider.name,
        feasibility=metrics["feasibility"], start_at=start,
        options={"pickup_service_minutes": pickup_minutes, "delivery_service_minutes": delivery_minutes,
                 "max_route_minutes": max_route_minutes, "note": note, "time_budget_s": TIME_BUDGET_S},
        input_summary={"depot": depot_dict(depot), "shipment_count": total,
                       "dispatches": [{"id": str(d.id), "reference": d.reference,
                                       "vehicle": v.registration_number, "vehicle_type": v.vehicle_type,
                                       "capacity": f"{float(v.capacity_value):g} {v.capacity_unit}",
                                       "courier": c.full_name} for d, v, c in usable]},
        metrics=metrics, baseline_metrics=baseline, comparison=comparison, warnings=warnings,
        unassigned=unroutable, dispatch_versions={str(d.id): d.version for d, _, _ in usable},
        total_distance_m=metrics.get("total_distance_m", 0), total_duration_s=metrics.get("total_duration_s", 0),
        assigned_count=assigned, unassigned_count=total - assigned, execution_ms=execution_ms,
        created_by_user_id=ctx.user_id, created_at=now))
    ctx.db.flush()
    spec_by_id = {sp.id: sp for sp in specs}
    for index, (d, v, c) in enumerate(usable, start=1):
        stops = routes.get(str(d.id), [])
        spec = spec_by_id[str(d.id)]
        ev = evaluate(problem, spec, stops, detail=True) if problem is not None else None
        rmetrics = metrics.get("routes", {}).get(str(d.id), {})
        route = repo.add(DispatchRoutePlanRoute(
            id=uuid.uuid4(), route_plan_id=plan.id, dispatch_id=d.id, vehicle_id=v.id, courier_id=c.id,
            status="proposed", route_index=index, stop_count=len(stops),
            shipment_count=len({s.job_id for s in stops}), distance_m=ev.distance_m if ev else 0,
            duration_s=ev.duration_s if ev else 0, start_at=start + timedelta(seconds=spec.start_s),
            end_at=start + timedelta(seconds=ev.end_s if ev and stops else spec.start_s),
            metrics={**rmetrics, "return_distance_m": ev.return_distance_m if ev else 0,
                     "return_travel_s": ev.return_travel_s if ev else 0}))
        ctx.db.flush()
        for seq, sched in enumerate(ev.schedule if ev else [], start=1):
            st = sched.stop
            repo.add(DispatchRoutePlanStop(
                id=uuid.uuid4(), route_plan_route_id=route.id, sequence=seq, stop_type=st.kind,
                shipment_id=uuid.UUID(st.job_id), city=st.label, latitude=Decimal(str(st.point.lat)).quantize(Decimal("0.000001")),
                longitude=Decimal(str(st.point.lon)).quantize(Decimal("0.000001")),
                planned_arrival_at=start + timedelta(seconds=sched.arrival_s),
                planned_departure_at=start + timedelta(seconds=sched.departure_s), wait_s=sched.wait_s,
                service_s=st.service_s, distance_from_prev_m=sched.distance_from_prev_m, travel_s=sched.travel_s,
                window_start_at=start + timedelta(seconds=st.earliest) if st.earliest is not None else None,
                window_end_at=start + timedelta(seconds=st.latest) if st.latest is not None else None,
                load_after={"weight_g": sched.load_weight_g, "volume_cm3": sched.load_volume_cm3,
                            "parcels": sched.load_parcels}))
    ctx.db.flush()
    ctx.audit("route_plan.created", target_type="route_plan", target_id=plan.id, plan_number=number,
              method=method_used, assigned=assigned, unassigned=total - assigned)
    return plan


# -------------------------------------------------------------- serializers
def plan_summary(plan: DispatchRoutePlan) -> dict[str, Any]:
    m = plan.metrics or {}
    return {"id": str(plan.id), "plan_number": plan.plan_number, "status": plan.status,
            "parent_plan_id": str(plan.parent_plan_id) if plan.parent_plan_id else None,
            "method_requested": plan.method_requested, "method_used": plan.method_used,
            "distance_provider": plan.distance_provider, "feasibility": plan.feasibility,
            "start_at": iso(plan.start_at), "total_distance_m": plan.total_distance_m,
            "total_duration_s": plan.total_duration_s, "assigned_count": plan.assigned_count,
            "unassigned_count": plan.unassigned_count, "route_count": m.get("route_count", 0),
            "vehicles": m.get("vehicles", 0), "capacity_utilization_pct": m.get("capacity_utilization_pct", {}),
            "execution_ms": plan.execution_ms, "created_at": iso(plan.created_at),
            "decided_at": iso(plan.decided_at), "decision_note": plan.decision_note,
            "dispatches": [d["reference"] for d in (plan.input_summary or {}).get("dispatches", [])],
            "comparison": plan.comparison}


def plan_detail(repo: TenantRepository, plan: DispatchRoutePlan) -> dict[str, Any]:
    routes = list(repo.db.scalars(repo.select(DispatchRoutePlanRoute, DispatchRoutePlanRoute.route_plan_id == plan.id)
                                  .order_by(DispatchRoutePlanRoute.route_index)))
    stops = list(repo.db.scalars(repo.select(DispatchRoutePlanStop, DispatchRoutePlanStop.route_plan_route_id.in_(
        [r.id for r in routes])).order_by(DispatchRoutePlanStop.sequence))) if routes else []
    shipments = {s.id: s for s in repo.get_many(Shipment, {s.shipment_id for s in stops})}
    dispatches = {d.id: d for d in repo.get_many(Dispatch, {r.dispatch_id for r in routes})}
    vehicles = {v.id: v for v in repo.get_many(Vehicle, {r.vehicle_id for r in routes})}
    couriers = {c.id: c for c in repo.get_many(Courier, {r.courier_id for r in routes if r.courier_id})}
    by_route: dict[uuid.UUID, list[DispatchRoutePlanStop]] = {}
    for s in stops:
        by_route.setdefault(s.route_plan_route_id, []).append(s)
    out_routes = []
    for r in routes:
        d, v, c = dispatches.get(r.dispatch_id), vehicles.get(r.vehicle_id), couriers.get(r.courier_id)
        out_routes.append({
            "id": str(r.id), "status": r.status, "route_index": r.route_index,
            "dispatch": {"id": str(r.dispatch_id), "reference": d.reference if d else None,
                         "status": d.status if d else None},
            "vehicle": {"id": str(r.vehicle_id), "registration_number": v.registration_number if v else None,
                        "vehicle_type": v.vehicle_type if v else None,
                        "capacity": f"{float(v.capacity_value):g} {v.capacity_unit}" if v else None},
            "courier": {"id": str(r.courier_id), "full_name": c.full_name} if c else None,
            "stop_count": r.stop_count, "shipment_count": r.shipment_count, "distance_m": r.distance_m,
            "duration_s": r.duration_s, "start_at": iso(r.start_at), "end_at": iso(r.end_at), "metrics": r.metrics,
            "stops": [{"sequence": s.sequence, "stop_type": s.stop_type, "shipment_id": str(s.shipment_id),
                       "tracking_number": shipments[s.shipment_id].tracking_number if s.shipment_id in shipments else None,
                       "priority": shipments[s.shipment_id].priority if s.shipment_id in shipments else None,
                       "city": s.city, "latitude": float(s.latitude), "longitude": float(s.longitude),
                       "planned_arrival_at": iso(s.planned_arrival_at),
                       "planned_departure_at": iso(s.planned_departure_at), "wait_s": s.wait_s,
                       "service_s": s.service_s, "distance_from_prev_m": s.distance_from_prev_m,
                       "travel_s": s.travel_s, "window_start_at": iso(s.window_start_at),
                       "window_end_at": iso(s.window_end_at), "load_after": s.load_after}
                      for s in by_route.get(r.id, [])]})
    return {**plan_summary(plan), "options": plan.options, "input_summary": plan.input_summary,
            "metrics": plan.metrics, "baseline_metrics": plan.baseline_metrics, "warnings": plan.warnings,
            "unassigned": plan.unassigned, "routes": out_routes,
            "can_accept": plan.status == "proposed", "can_reject": plan.status == "proposed"}


# ---------------------------------------------------------------- endpoints
def create_plan(ctx: Ctx) -> Result:
    from .commercial import require_feature
    require_feature(ctx, "advanced_routing")
    req = ctx.body(RoutePlanCreate)
    ctx.rate_limit(f"route-plans:org:{ctx.org_id}", 60, 3600)
    repo = _repo(ctx)
    plan = _run(ctx, repo, dispatch_ids=req.dispatch_ids, extra_ids=req.shipment_ids, depot_id=req.depot_id,
                method=req.method, start_at=req.start_at, pickup_minutes=req.pickup_service_minutes,
                delivery_minutes=req.delivery_service_minutes, max_route_minutes=req.max_route_minutes,
                note=req.note, parent=None)
    return Result(plan_detail(repo, plan), 201)


def reoptimize_dispatch(ctx: Ctx) -> Result:
    from .commercial import require_feature
    require_feature(ctx, "advanced_routing")
    req = ctx.body(ReoptimizeRequest) if ctx.raw_body else ReoptimizeRequest()
    ctx.rate_limit(f"route-plans:org:{ctx.org_id}", 60, 3600)
    repo = _repo(ctx)
    dispatch = repo.require(Dispatch, ctx.path_uuid("dispatch_id"), "dispatch")
    current = active_route(repo, dispatch.id)
    parent = repo.get(DispatchRoutePlan, current.route_plan_id) if current else None
    depot_id = req.depot_id or (parent.depot_id if parent else None)
    if depot_id is None:
        depots = list(ctx.db.scalars(repo.select(Depot, Depot.active.is_(True)).limit(2)))
        if len(depots) != 1:
            raise ApiError(422, "depot_required", "Choose the depot this dispatch starts and ends at")
        depot_id = depots[0].id
    plan = _run(ctx, repo, dispatch_ids=[dispatch.id], extra_ids=[], depot_id=depot_id, method=req.method,
                start_at=req.start_at, pickup_minutes=req.pickup_service_minutes,
                delivery_minutes=req.delivery_service_minutes, max_route_minutes=req.max_route_minutes,
                note="Re-optimisation", parent=parent)
    return Result(plan_detail(repo, plan), 201)


def list_plans(ctx: Ctx) -> dict[str, Any]:
    limit, offset = page_params(ctx)
    repo = _repo(ctx)
    stmt = repo.select(DispatchRoutePlan)
    if ctx.query.get("status"):
        stmt = stmt.where(DispatchRoutePlan.status.in_(ctx.query["status"].split(",")))
    if ctx.query.get("dispatch_id"):
        try:
            dispatch_id = uuid.UUID(ctx.query["dispatch_id"])
        except ValueError:
            raise ApiError(422, "validation_error", "dispatch_id must be a UUID") from None
        stmt = stmt.where(DispatchRoutePlan.id.in_(select(DispatchRoutePlanRoute.route_plan_id).where(
            DispatchRoutePlanRoute.organization_id == ctx.org_id, DispatchRoutePlanRoute.dispatch_id == dispatch_id)))
    total = repo.count(stmt)
    rows = ctx.db.scalars(stmt.order_by(DispatchRoutePlan.plan_number.desc()).limit(limit).offset(offset)).all()
    return paged([plan_summary(p) for p in rows], total, limit, offset)


def get_plan(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    return plan_detail(repo, repo.require(DispatchRoutePlan, ctx.path_uuid("plan_id"), "route_plan"))


def compare_plans(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    try:
        a_id, b_id = uuid.UUID(ctx.query.get("a", "")), uuid.UUID(ctx.query.get("b", ""))
    except ValueError:
        raise ApiError(422, "validation_error", "Provide two plan ids as ?a=<id>&b=<id>") from None
    a = plan_detail(repo, repo.require(DispatchRoutePlan, a_id, "route_plan"))
    b = plan_detail(repo, repo.require(DispatchRoutePlan, b_id, "route_plan"))

    def assignment(plan: dict[str, Any]) -> dict[str, str]:
        return {s["tracking_number"]: r["dispatch"]["reference"] for r in plan["routes"] for s in r["stops"]
                if s["stop_type"] == "delivery"}

    pa, pb = assignment(a), assignment(b)
    moved = sorted(t for t in pa.keys() & pb.keys() if pa[t] != pb[t])
    return {"a": a, "b": b, "delta": {
        "total_distance_m": b["total_distance_m"] - a["total_distance_m"],
        "total_duration_s": b["total_duration_s"] - a["total_duration_s"],
        "assigned_count": b["assigned_count"] - a["assigned_count"],
        "route_count": b["route_count"] - a["route_count"],
        "distance_change_pct": round((b["total_distance_m"] - a["total_distance_m"]) / a["total_distance_m"] * 100, 2)
        if a["total_distance_m"] else None,
        "only_in_a": sorted(pa.keys() - pb.keys()), "only_in_b": sorted(pb.keys() - pa.keys()),
        "moved_between_dispatches": moved,
        "comparable": pa.keys() == pb.keys()}}


def accept_plan(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(PlanDecision) if ctx.raw_body else PlanDecision()
    repo = _repo(ctx)
    plan = repo.require(DispatchRoutePlan, ctx.path_uuid("plan_id"), "route_plan", lock=True)
    if plan.status != "proposed":
        raise ApiError(409, "plan_not_proposed", f"Plan #{plan.plan_number} is already {plan.status}")
    routes = list(ctx.db.scalars(repo.select(DispatchRoutePlanRoute, DispatchRoutePlanRoute.route_plan_id == plan.id)
                                 .order_by(DispatchRoutePlanRoute.route_index)))
    dispatches = {d.id: d for d in repo.get_many(Dispatch, [r.dispatch_id for r in routes], lock=True)}
    stale = [d.reference for d in dispatches.values()
             if plan.dispatch_versions.get(str(d.id)) != d.version or d.status not in DISPATCH_EDITABLE]
    if stale:
        raise ApiError(409, "stale_plan", "These dispatches changed after the plan was computed; re-optimise first",
                       {"dispatches": sorted(stale)})
    plan_stops = list(ctx.db.scalars(repo.select(DispatchRoutePlanStop, DispatchRoutePlanStop.route_plan_route_id.in_(
        [r.id for r in routes])).order_by(DispatchRoutePlanStop.sequence))) if routes else []
    wanted: dict[uuid.UUID, list[uuid.UUID]] = {r.dispatch_id: [] for r in routes}
    route_of = {r.id: r for r in routes}
    for s in plan_stops:
        if s.stop_type == "delivery":
            wanted[route_of[s.route_plan_route_id].dispatch_id].append(s.shipment_id)
    planned_ids = [sid for ids in wanted.values() for sid in ids]
    shipments = {s.id: s for s in repo.get_many(Shipment, planned_ids, lock=True)}
    not_ok = [s.tracking_number for s in shipments.values() if s.status not in SHIPMENT_DISPATCHABLE]
    elsewhere = list(ctx.db.scalars(select(DispatchAssignment.shipment_id).where(
        DispatchAssignment.organization_id == ctx.org_id, DispatchAssignment.status == "active",
        DispatchAssignment.shipment_id.in_(planned_ids), DispatchAssignment.dispatch_id.not_in(list(wanted)))))
    if not_ok or elsewhere:
        raise ApiError(409, "stale_plan", "Some planned shipments changed status or were assigned elsewhere; "
                                          "re-optimise first",
                       {"tracking_numbers": sorted(not_ok + [shipments[i].tracking_number for i in elsewhere
                                                            if i in shipments])})
    now = utcnow()
    # 1) remove assignments that the plan moves or drops, 2) add new ones, 3) set sequences.
    for dispatch_id, ids in wanted.items():
        d = dispatches[dispatch_id]
        for a in ctx.db.scalars(repo.select(DispatchAssignment, DispatchAssignment.dispatch_id == dispatch_id,
                                            DispatchAssignment.status == "active").with_for_update()):
            if a.shipment_id not in ids:
                a.status, a.removed_at, a.removed_by_user_id = "removed", now, ctx.user_id
                a.removal_reason = f"Not in accepted route plan #{plan.plan_number}"
                s = repo.get(Shipment, a.shipment_id)
                if s is not None:
                    record_event(ctx, repo, s, "dispatch_removed", source="system",
                                 description=f"Removed from dispatch {d.reference} by route plan #{plan.plan_number}",
                                 details={"dispatch_id": str(d.id), "route_plan_id": str(plan.id)})
        invalidate_active_route(ctx, repo, d, f"Replaced by route plan #{plan.plan_number}")
    ctx.db.flush()
    for dispatch_id, ids in wanted.items():
        d = dispatches[dispatch_id]
        current = {a.shipment_id: a for a in ctx.db.scalars(repo.select(
            DispatchAssignment, DispatchAssignment.dispatch_id == dispatch_id, DispatchAssignment.status == "active"))}
        for seq, sid in enumerate(ids, start=1):
            if sid in current:
                current[sid].sequence = seq
            else:
                repo.add(DispatchAssignment(dispatch_id=dispatch_id, shipment_id=sid, sequence=seq, status="active",
                                            assigned_by_user_id=ctx.user_id))
                record_event(ctx, repo, shipments[sid], "dispatch_assigned", source="system",
                             description=f"Assigned to dispatch {d.reference} by route plan #{plan.plan_number}",
                             details={"dispatch_id": str(d.id), "route_plan_id": str(plan.id)})
        ctx.db.flush()
        vehicle = repo.get(Vehicle, d.vehicle_id) if d.vehicle_id else None
        _enforce_capacity(vehicle, _load_summary(repo, _active_shipment_ids(repo, d.id)))
        d.version += 1
    for s in plan_stops:
        r = route_of[s.route_plan_route_id]
        repo.add(DispatchStop(id=uuid.uuid4(), dispatch_id=r.dispatch_id, route_plan_id=plan.id,
                              route_plan_stop_id=s.id, shipment_id=s.shipment_id, sequence=s.sequence,
                              stop_type=s.stop_type, status="pending", planned_arrival_at=s.planned_arrival_at,
                              planned_departure_at=s.planned_departure_at,
                              distance_from_prev_m=s.distance_from_prev_m, travel_s=s.travel_s,
                              service_s=s.service_s))
    for r in routes:
        r.status = "accepted"
    plan.status, plan.decided_at, plan.decided_by_user_id, plan.decision_note = "accepted", now, ctx.user_id, req.note
    ctx.db.flush()
    ctx.audit("route_plan.accepted", target_type="route_plan", target_id=plan.id, plan_number=plan.plan_number,
              dispatches=sorted(d.reference for d in dispatches.values()))
    return plan_detail(repo, plan)


def reject_plan(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(PlanDecision) if ctx.raw_body else PlanDecision()
    repo = _repo(ctx)
    plan = repo.require(DispatchRoutePlan, ctx.path_uuid("plan_id"), "route_plan", lock=True)
    if plan.status != "proposed":
        raise ApiError(409, "plan_not_proposed", f"Plan #{plan.plan_number} is already {plan.status}")
    for r in ctx.db.scalars(repo.select(DispatchRoutePlanRoute, DispatchRoutePlanRoute.route_plan_id == plan.id)):
        r.status = "rejected"
    plan.status, plan.decided_at, plan.decided_by_user_id = "rejected", utcnow(), ctx.user_id
    plan.decision_note = req.note
    ctx.audit("route_plan.rejected", target_type="route_plan", target_id=plan.id, plan_number=plan.plan_number)
    return plan_detail(repo, plan)


def dispatch_route(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    dispatch = repo.require(Dispatch, ctx.path_uuid("dispatch_id"), "dispatch")
    detail = dispatch_detail(repo, dispatch)
    return {"dispatch": {k: detail[k] for k in ("id", "reference", "status")}, "route": detail.get("route")}
