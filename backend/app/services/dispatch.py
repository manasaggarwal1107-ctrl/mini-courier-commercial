"""Dispatch (delivery run) lifecycle, resource reservation and shipment assignment (Phase 05).

Double-booking is prevented in three layers:
1. Row locks (``SELECT ... FOR UPDATE`` on PostgreSQL) on the courier, vehicle,
   dispatch and shipment rows touched by a request, so concurrent requests
   serialise and re-check state.
2. Service rules (availability, eligibility, capacity, state machine).
3. Partial unique indexes in the database (one reserving dispatch per courier and
   per vehicle; one active assignment per shipment) as the final guarantee.
"""
from __future__ import annotations

import secrets
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ..api.framework import Ctx, Result, constraint_text, iso, page_params, paged, utcnow
from ..db.operations import Courier, Dispatch, DispatchAssignment, Shipment, ShipmentParcel, Vehicle
from ..domain.lifecycle import (DISPATCH_EDITABLE, DISPATCH_RESERVING, DISPATCH_TRANSITIONS, SHIPMENT_DISPATCHABLE,
                                DispatchStatus, ShipmentStatus, dispatch_transition_allowed,
                                shipment_transition_allowed, volume_m3)
from ..errors import ApiError
from ..repositories.tenant import TenantRepository
from ..schemas.operations import (AssignShipments, DispatchCreate, DispatchTransition, DispatchUpdate,
                                  RemoveAssignment)
from .fleet import courier_dict, vehicle_dict
from .route_state import invalidate_active_route, route_summary
from .shipments import apply_transition, record_event, shipment_summary


def _repo(ctx: Ctx) -> TenantRepository:
    return TenantRepository(ctx.db, ctx.org_id)


# ---------------------------------------------------------------- load/capacity
def _load_summary(repo: TenantRepository, shipment_ids: list[uuid.UUID]) -> dict[str, Any]:
    if not shipment_ids:
        return {"shipments": 0, "parcels": 0, "weight_kg": 0.0, "volume_m3": 0.0, "parcels_without_dimensions": 0}
    parcels = repo.db.scalars(repo.select(ShipmentParcel, ShipmentParcel.shipment_id.in_(shipment_ids))).all()
    volume, unknown = Decimal(0), 0
    for p in parcels:
        v = volume_m3(p.length_mm, p.width_mm, p.height_mm)
        if v is None:
            unknown += 1
        else:
            volume += v
    return {"shipments": len(shipment_ids), "parcels": len(parcels),
            "weight_kg": float(Decimal(sum(p.weight_g for p in parcels)) / 1000),
            "volume_m3": float(round(volume, 4)), "parcels_without_dimensions": unknown}


def _capacity_check(vehicle: Vehicle | None, load: dict[str, Any]) -> dict[str, Any]:
    """Return utilisation info; raise if the load exceeds a measurable capacity."""
    if vehicle is None:
        return {"unit": None, "capacity": None, "used": None, "utilisation_pct": None, "verifiable": False}
    capacity = float(vehicle.capacity_value)
    used = {"kg": load["weight_kg"], "m3": load["volume_m3"], "parcels": float(load["parcels"])}[vehicle.capacity_unit]
    verifiable = not (vehicle.capacity_unit == "m3" and load["parcels_without_dimensions"])
    return {"unit": vehicle.capacity_unit, "capacity": capacity, "used": round(used, 4),
            "utilisation_pct": round(used / capacity * 100, 1) if capacity else None, "verifiable": verifiable,
            "exceeded": used > capacity}


def _enforce_capacity(vehicle: Vehicle | None, load: dict[str, Any]) -> None:
    info = _capacity_check(vehicle, load)
    if info.get("exceeded"):
        raise ApiError(409, "capacity_exceeded",
                       f"Load of {info['used']} {info['unit']} exceeds vehicle capacity of {info['capacity']} {info['unit']}",
                       info)


def _active_shipment_ids(repo: TenantRepository, dispatch_id: uuid.UUID) -> list[uuid.UUID]:
    return list(repo.db.scalars(select(DispatchAssignment.shipment_id).where(
        DispatchAssignment.organization_id == repo.organization_id, DispatchAssignment.dispatch_id == dispatch_id,
        DispatchAssignment.status == "active")))


# ------------------------------------------------------------------ serializers
def dispatch_summary(d: Dispatch, courier: Courier | None, vehicle: Vehicle | None, active_count: int) -> dict[str, Any]:
    return {"id": str(d.id), "reference": d.reference, "status": d.status,
            "planned_departure_at": iso(d.planned_departure_at), "actual_departure_at": iso(d.actual_departure_at),
            "completed_at": iso(d.completed_at), "cancelled_at": iso(d.cancelled_at),
            "courier": None if courier is None else {"id": str(courier.id), "full_name": courier.full_name,
                                                     "availability": courier.availability},
            "vehicle": None if vehicle is None else {"id": str(vehicle.id), "registration_number": vehicle.registration_number,
                                                     "vehicle_type": vehicle.vehicle_type,
                                                     "availability": vehicle.availability},
            "shipment_count": active_count, "created_at": iso(d.created_at), "updated_at": iso(d.updated_at)}


def dispatch_detail(repo: TenantRepository, d: Dispatch) -> dict[str, Any]:
    courier = repo.get(Courier, d.courier_id) if d.courier_id else None
    vehicle = repo.get(Vehicle, d.vehicle_id) if d.vehicle_id else None
    rows = repo.db.execute(select(DispatchAssignment, Shipment).join(
        Shipment, (Shipment.id == DispatchAssignment.shipment_id) & (Shipment.organization_id == DispatchAssignment.organization_id))
        .where(DispatchAssignment.organization_id == repo.organization_id, DispatchAssignment.dispatch_id == d.id)
        .order_by(DispatchAssignment.created_at)).unique().all()
    counted = {"completed"} if d.status == DispatchStatus.COMPLETED else {"active"}
    load = _load_summary(repo, [s.id for a, s in rows if a.status in counted])
    assignments = [{"id": str(a.id), "status": a.status, "sequence": a.sequence, "assigned_at": iso(a.created_at),
                    "removed_at": iso(a.removed_at), "removal_reason": a.removal_reason,
                    "shipment": shipment_summary(s)} for a, s in rows]
    return {**dispatch_summary(d, courier, vehicle, sum(1 for a, _ in rows if a.status == "active")),
            "notes": d.notes, "version": d.version, "editable": d.status in DISPATCH_EDITABLE,
            "allowed_transitions": sorted(t.value for t in DISPATCH_TRANSITIONS[DispatchStatus(d.status)]),
            "courier_detail": courier_dict(courier) if courier else None,
            "vehicle_detail": vehicle_dict(vehicle) if vehicle else None,
            "load": load, "capacity": _capacity_check(vehicle, load), "assignments": assignments,
            "route": route_summary(repo, d)}


# ------------------------------------------------------------------- resources
def _eligible_courier(repo: TenantRepository, courier_id: uuid.UUID, *, lock: bool) -> Courier:
    courier = repo.require(Courier, courier_id, "courier", lock=lock)
    if courier.employment_status != "active":
        raise ApiError(409, "courier_inactive", f"{courier.full_name} is not an active courier")
    return courier


def _eligible_vehicle(repo: TenantRepository, vehicle_id: uuid.UUID, *, lock: bool) -> Vehicle:
    vehicle = repo.require(Vehicle, vehicle_id, "vehicle", lock=lock)
    if vehicle.status != "active":
        raise ApiError(409, "vehicle_inactive", f"Vehicle {vehicle.registration_number} is {vehicle.status}")
    return vehicle


def _reserve(courier: Courier, vehicle: Vehicle) -> None:
    if courier.availability != "available":
        raise ApiError(409, "courier_unavailable",
                       f"{courier.full_name} is {courier.availability.replace('_', ' ')} and cannot be assigned")
    if vehicle.availability != "available":
        raise ApiError(409, "vehicle_unavailable",
                       f"Vehicle {vehicle.registration_number} is {vehicle.availability.replace('_', ' ')}")
    courier.availability, vehicle.availability = "assigned", "assigned"
    courier.version += 1
    vehicle.version += 1


def _release(repo: TenantRepository, d: Dispatch) -> None:
    for model, label, field in ((Courier, "courier", d.courier_id), (Vehicle, "vehicle", d.vehicle_id)):
        if field is None:
            continue
        row = repo.get(model, field, lock=True)
        if row is not None and row.availability in {"assigned", "on_duty", "in_use"}:
            row.availability = "available"
            row.version += 1


def _flush_reservation(ctx: Ctx) -> None:
    try:
        ctx.db.flush()
    except IntegrityError as exc:
        text = constraint_text(exc)
        if "courier" in text:
            raise ApiError(409, "courier_double_booked", "This courier is already on another active dispatch") from None
        if "vehicle" in text:
            raise ApiError(409, "vehicle_double_booked", "This vehicle is already on another active dispatch") from None
        if "shipment" in text or "assignment" in text:
            raise ApiError(409, "shipment_already_assigned", "A shipment is already on another active dispatch") from None
        raise


def _new_reference(ctx: Ctx) -> str:
    stamp = utcnow().strftime("%y%m%d")
    for _ in range(10):
        candidate = f"DSP-{stamp}-{secrets.token_hex(3).upper()}"
        if ctx.db.scalar(select(Dispatch.id).where(Dispatch.organization_id == ctx.org_id,
                                                   Dispatch.reference == candidate)) is None:
            return candidate
    raise ApiError(503, "reference_exhausted", "Could not allocate a dispatch reference; retry")


# ------------------------------------------------------------------- endpoints
def list_dispatches(ctx: Ctx) -> dict[str, Any]:
    limit, offset = page_params(ctx)
    repo = _repo(ctx)
    stmt = repo.select(Dispatch)
    if ctx.query.get("status"):
        stmt = stmt.where(Dispatch.status.in_(ctx.query["status"].split(",")))
    for key in ("courier_id", "vehicle_id"):
        if ctx.query.get(key):
            try:
                stmt = stmt.where(getattr(Dispatch, key) == uuid.UUID(ctx.query[key]))
            except ValueError:
                raise ApiError(422, "validation_error", f"{key} must be a UUID") from None
    total = repo.count(stmt)
    rows = ctx.db.scalars(stmt.order_by(Dispatch.created_at.desc(), Dispatch.id).limit(limit).offset(offset)).all()
    couriers = {c.id: c for c in repo.get_many(Courier, {d.courier_id for d in rows if d.courier_id})}
    vehicles = {v.id: v for v in repo.get_many(Vehicle, {d.vehicle_id for d in rows if d.vehicle_id})}
    counts = dict(ctx.db.execute(select(DispatchAssignment.dispatch_id, func.count()).where(
        DispatchAssignment.organization_id == ctx.org_id, DispatchAssignment.status == "active",
        DispatchAssignment.dispatch_id.in_([d.id for d in rows])).group_by(DispatchAssignment.dispatch_id)).all()) if rows else {}
    return paged([dispatch_summary(d, couriers.get(d.courier_id), vehicles.get(d.vehicle_id), counts.get(d.id, 0))
                  for d in rows], total, limit, offset)


def create_dispatch(ctx: Ctx) -> Result:
    req = ctx.body(DispatchCreate)
    repo = _repo(ctx)
    if req.courier_id:
        _eligible_courier(repo, req.courier_id, lock=False)
    if req.vehicle_id:
        _eligible_vehicle(repo, req.vehicle_id, lock=False)
    dispatch = repo.add(Dispatch(id=uuid.uuid4(), reference=_new_reference(ctx), courier_id=req.courier_id,
                                 vehicle_id=req.vehicle_id, planned_departure_at=req.planned_departure_at,
                                 notes=req.notes, created_by_user_id=ctx.user_id,
                                 status=DispatchStatus.PLANNED if req.planned_departure_at else DispatchStatus.DRAFT))
    ctx.db.flush()
    ctx.audit("dispatch.created", target_type="dispatch", target_id=dispatch.id)
    return Result(dispatch_detail(repo, dispatch), 201)


def _load(ctx: Ctx, *, lock: bool = False) -> tuple[TenantRepository, Dispatch]:
    repo = _repo(ctx)
    return repo, repo.require(Dispatch, ctx.path_uuid("dispatch_id"), "dispatch", lock=lock)


def get_dispatch(ctx: Ctx) -> dict[str, Any]:
    repo, dispatch = _load(ctx)
    return dispatch_detail(repo, dispatch)


def update_dispatch(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(DispatchUpdate)
    repo, d = _load(ctx, lock=True)
    if d.version != req.version:
        raise ApiError(409, "stale_version", "This dispatch was changed by someone else. Reload and try again.")
    if d.status not in DISPATCH_EDITABLE:
        raise ApiError(409, "dispatch_locked", f"A dispatch that is {d.status.replace('_', ' ')} cannot be edited")
    fields = req.model_dump(exclude_unset=True, exclude={"version"})
    reserving = d.status in DISPATCH_RESERVING
    if "courier_id" in fields and fields["courier_id"] != d.courier_id:
        if reserving and fields["courier_id"] is None:
            raise ApiError(409, "resource_required", "An assigned dispatch must keep a courier")
        new = _eligible_courier(repo, fields["courier_id"], lock=True) if fields["courier_id"] else None
        if reserving and new is not None:
            if new.availability != "available":
                raise ApiError(409, "courier_unavailable", f"{new.full_name} is not available")
            old = repo.get(Courier, d.courier_id, lock=True) if d.courier_id else None
            if old is not None:
                old.availability = "available"
            new.availability = "assigned"
        d.courier_id = new.id if new else None
    if "vehicle_id" in fields and fields["vehicle_id"] != d.vehicle_id:
        if reserving and fields["vehicle_id"] is None:
            raise ApiError(409, "resource_required", "An assigned dispatch must keep a vehicle")
        new_v = _eligible_vehicle(repo, fields["vehicle_id"], lock=True) if fields["vehicle_id"] else None
        if new_v is not None:
            _enforce_capacity(new_v, _load_summary(repo, _active_shipment_ids(repo, d.id)))
        if reserving and new_v is not None:
            if new_v.availability != "available":
                raise ApiError(409, "vehicle_unavailable", f"Vehicle {new_v.registration_number} is not available")
            old_v = repo.get(Vehicle, d.vehicle_id, lock=True) if d.vehicle_id else None
            if old_v is not None:
                old_v.availability = "available"
            new_v.availability = "assigned"
        d.vehicle_id = new_v.id if new_v else None
    if "planned_departure_at" in fields:
        if fields["planned_departure_at"] is None and d.status != DispatchStatus.DRAFT:
            raise ApiError(409, "planned_time_required", "A planned dispatch needs a planned departure time")
        d.planned_departure_at = fields["planned_departure_at"]
    if "notes" in fields:
        d.notes = fields["notes"]
    d.version += 1
    _flush_reservation(ctx)
    ctx.audit("dispatch.updated", target_type="dispatch", target_id=d.id, fields=sorted(fields))
    return dispatch_detail(repo, d)


def transition_dispatch(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(DispatchTransition)
    repo, d = _load(ctx, lock=True)
    apply_dispatch_transition(ctx, repo, d, req.status, req.reason)
    return dispatch_detail(repo, d)


def apply_dispatch_transition(ctx: Ctx, repo: TenantRepository, d: Dispatch, status: str, reason: str | None = None,
                              *, source: str = "system") -> None:
    """Validate and apply a dispatch state change (caller holds the dispatch row lock)."""
    target = DispatchStatus(status)
    if not dispatch_transition_allowed(d.status, target):
        raise ApiError(409, "invalid_transition",
                       f"A dispatch cannot move from {d.status.replace('_', ' ')} to {target.value.replace('_', ' ')}",
                       {"from": d.status, "to": target.value,
                        "allowed": sorted(t.value for t in DISPATCH_TRANSITIONS[DispatchStatus(d.status)])})
    now = utcnow()
    previous = DispatchStatus(d.status)
    active_ids = _active_shipment_ids(repo, d.id)

    if target == DispatchStatus.PLANNED and d.planned_departure_at is None:
        raise ApiError(409, "planned_time_required", "Set a planned departure time first")
    if target == DispatchStatus.ASSIGNED and previous == DispatchStatus.PLANNED:
        if d.courier_id is None or d.vehicle_id is None:
            raise ApiError(409, "resource_required", "Assign both a courier and a vehicle first")
        courier = _eligible_courier(repo, d.courier_id, lock=True)
        vehicle = _eligible_vehicle(repo, d.vehicle_id, lock=True)
        _enforce_capacity(vehicle, _load_summary(repo, active_ids))
        _reserve(courier, vehicle)
    if target == DispatchStatus.PLANNED and previous == DispatchStatus.ASSIGNED:
        _release(repo, d)
    if target == DispatchStatus.READY:
        if not active_ids:
            raise ApiError(409, "no_shipments", "Assign at least one shipment before marking the dispatch ready")
        _enforce_capacity(repo.get(Vehicle, d.vehicle_id) if d.vehicle_id else None, _load_summary(repo, active_ids))
    if target == DispatchStatus.IN_PROGRESS:
        if not active_ids:
            raise ApiError(409, "no_shipments", "A dispatch cannot depart without shipments")
        d.actual_departure_at = now
        courier = repo.require(Courier, d.courier_id, "courier", lock=True)  # type: ignore[arg-type]
        vehicle = repo.require(Vehicle, d.vehicle_id, "vehicle", lock=True)  # type: ignore[arg-type]
        courier.availability, vehicle.availability = "on_duty", "in_use"
        for shipment in repo.get_many(Shipment, active_ids, lock=True):
            if shipment_transition_allowed(shipment.status, ShipmentStatus.OUT_FOR_DELIVERY):
                apply_transition(ctx, repo, shipment, ShipmentStatus.OUT_FOR_DELIVERY, source=source,
                                 description=f"Departed on dispatch {d.reference}", check_permission=False,
                                 dispatch_id=d.id)
    if target == DispatchStatus.COMPLETED:
        pending = [s.tracking_number for s in repo.get_many(Shipment, active_ids)
                   if s.status == ShipmentStatus.OUT_FOR_DELIVERY]
        if pending:
            raise ApiError(409, "shipments_unresolved",
                           "Record delivered or delivery failed for every out-for-delivery shipment first",
                           {"tracking_numbers": pending})
        d.completed_at = now
        _close_assignments(ctx, repo, d, "completed", None)
        _release(repo, d)
    if target == DispatchStatus.CANCELLED:
        d.cancelled_at = now
        _close_assignments(ctx, repo, d, "removed", reason or "Dispatch cancelled")
        invalidate_active_route(ctx, repo, d, "Dispatch cancelled")
        if previous in DISPATCH_RESERVING:
            _release(repo, d)
    d.status = target.value
    d.version += 1
    _flush_reservation(ctx)
    ctx.audit("dispatch.status_changed", target_type="dispatch", target_id=d.id, previous=previous.value,
              status=target.value)


def _close_assignments(ctx: Ctx, repo: TenantRepository, d: Dispatch, status: str, reason: str | None) -> None:
    rows = ctx.db.scalars(repo.select(DispatchAssignment, DispatchAssignment.dispatch_id == d.id,
                                      DispatchAssignment.status == "active").with_for_update()).all()
    now = utcnow()
    shipments = {s.id: s for s in repo.get_many(Shipment, [a.shipment_id for a in rows])}
    for a in rows:
        a.status = status
        if status == "removed":
            a.removed_at, a.removed_by_user_id, a.removal_reason = now, ctx.user_id, reason
        if a.shipment_id in shipments:
            record_event(ctx, repo, shipments[a.shipment_id],
                         "dispatch_completed" if status == "completed" else "dispatch_removed",
                         description=f"Dispatch {d.reference} {'completed' if status == 'completed' else 'cancelled'}",
                         source="system", details={"dispatch_id": str(d.id)})


def assign_shipments(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(AssignShipments)
    repo, d = _load(ctx, lock=True)
    if d.status not in DISPATCH_EDITABLE:
        raise ApiError(409, "dispatch_locked", f"Shipments cannot be added to a dispatch that is {d.status.replace('_', ' ')}")
    ids = list(dict.fromkeys(req.shipment_ids))
    shipments = repo.get_many(Shipment, ids, lock=True)
    if len(shipments) != len(ids):
        # Foreign-tenant ids look exactly like missing ids.
        raise ApiError(404, "shipment_not_found", "One or more shipments were not found")
    ineligible = [s.tracking_number for s in shipments if s.status not in SHIPMENT_DISPATCHABLE]
    if ineligible:
        raise ApiError(409, "shipment_not_dispatchable",
                       "Only submitted, undelivered shipments can be dispatched (not draft, out for delivery, "
                       "delivered, returned or cancelled)", {"tracking_numbers": ineligible})
    taken = ctx.db.execute(select(Shipment.tracking_number).join(
        DispatchAssignment, (DispatchAssignment.shipment_id == Shipment.id)
        & (DispatchAssignment.organization_id == Shipment.organization_id))
        .where(DispatchAssignment.organization_id == ctx.org_id, DispatchAssignment.shipment_id.in_(ids),
               DispatchAssignment.status == "active")).scalars().all()
    if taken:
        raise ApiError(409, "shipment_already_assigned", "Some shipments are already on an active dispatch",
                       {"tracking_numbers": sorted(taken)})
    current = _active_shipment_ids(repo, d.id)
    vehicle = repo.get(Vehicle, d.vehicle_id) if d.vehicle_id else None
    _enforce_capacity(vehicle, _load_summary(repo, current + ids))
    next_seq = (ctx.db.scalar(select(func.max(DispatchAssignment.sequence)).where(
        DispatchAssignment.organization_id == ctx.org_id, DispatchAssignment.dispatch_id == d.id)) or 0) + 1
    for offset, shipment in enumerate(sorted(shipments, key=lambda s: ids.index(s.id))):
        repo.add(DispatchAssignment(dispatch_id=d.id, shipment_id=shipment.id, sequence=next_seq + offset,
                                    status="active", assigned_by_user_id=ctx.user_id))
        record_event(ctx, repo, shipment, "dispatch_assigned", description=f"Assigned to dispatch {d.reference}",
                     details={"dispatch_id": str(d.id)})
    invalidate_active_route(ctx, repo, d, "Shipments were added manually; re-optimise the route")
    d.version += 1
    _flush_reservation(ctx)
    return dispatch_detail(repo, d)


def remove_assignment(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(RemoveAssignment) if ctx.raw_body else RemoveAssignment()
    repo, d = _load(ctx, lock=True)
    if d.status not in DISPATCH_EDITABLE:
        raise ApiError(409, "dispatch_locked", f"Shipments cannot be removed from a dispatch that is {d.status.replace('_', ' ')}")
    shipment_id = ctx.path_uuid("shipment_id")
    assignment = ctx.db.scalar(repo.select(DispatchAssignment, DispatchAssignment.dispatch_id == d.id,
                                           DispatchAssignment.shipment_id == shipment_id,
                                           DispatchAssignment.status == "active").with_for_update())
    if assignment is None:
        raise ApiError(404, "assignment_not_found", "This shipment is not on this dispatch")
    assignment.status, assignment.removed_at = "removed", utcnow()
    assignment.removed_by_user_id, assignment.removal_reason = ctx.user_id, req.reason
    shipment = repo.require(Shipment, shipment_id, "shipment")
    record_event(ctx, repo, shipment, "dispatch_removed", description=f"Removed from dispatch {d.reference}",
                 details={"dispatch_id": str(d.id), "reason": req.reason})
    invalidate_active_route(ctx, repo, d, "A shipment was removed manually; re-optimise the route")
    d.version += 1
    return dispatch_detail(repo, d)


def dispatch_options(_: Ctx) -> dict[str, Any]:
    return {"statuses": [s.value for s in DispatchStatus],
            "transitions": {s.value: sorted(t.value for t in nxt) for s, nxt in DISPATCH_TRANSITIONS.items()}}
