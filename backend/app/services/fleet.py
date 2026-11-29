"""Courier and vehicle management (Phase 05)."""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from ..api.framework import Ctx, Result, constraint_text, iso, page_params, paged
from ..db.identity import OrganizationMembership
from ..db.operations import Courier, Dispatch, DISPATCH_RESERVING_STATUSES, Vehicle
from ..errors import ApiError
from ..domain.lifecycle import cm_to_mm, grams_to_kg, kg_to_grams, mm_to_cm
from ..repositories.tenant import TenantRepository
from ..schemas.operations import (CourierAvailabilityUpdate, CourierCreate, CourierUpdate, VehicleAvailabilityUpdate,
                                  VehicleCreate, VehicleUpdate)

RESERVED_COURIER = {"assigned", "on_duty"}
RESERVED_VEHICLE = {"assigned", "in_use"}


def courier_dict(c: Courier) -> dict[str, Any]:
    return {"id": str(c.id), "full_name": c.full_name, "phone": c.phone, "email": c.email,
            "employment_type": c.employment_type, "employment_status": c.employment_status,
            "availability": c.availability, "user_id": str(c.user_id) if c.user_id else None, "notes": c.notes,
            "version": c.version, "created_at": iso(c.created_at), "updated_at": iso(c.updated_at)}


def vehicle_dict(v: Vehicle) -> dict[str, Any]:
    return {"id": str(v.id), "registration_number": v.registration_number, "vehicle_type": v.vehicle_type,
            "capacity_value": float(v.capacity_value), "capacity_unit": v.capacity_unit, "make": v.make,
            "model": v.model, "status": v.status, "availability": v.availability,
            "maintenance_notes": v.maintenance_notes, "version": v.version,
            "average_speed_kmh": float(v.average_speed_kmh) if v.average_speed_kmh is not None else None,
            "max_route_minutes": v.max_route_minutes,
            "max_parcel_weight_kg": grams_to_kg(v.max_parcel_weight_g) if v.max_parcel_weight_g else None,
            "max_parcel_length_cm": mm_to_cm(v.max_parcel_length_mm),
            "volume_capacity_m3": float(v.volume_capacity_m3) if v.volume_capacity_m3 is not None else None,
            "parcel_capacity": v.parcel_capacity,
            "created_at": iso(v.created_at), "updated_at": iso(v.updated_at)}


ROUTING_FIELDS = ("average_speed_kmh", "max_route_minutes", "max_parcel_weight_kg", "max_parcel_length_cm",
                  "volume_capacity_m3", "parcel_capacity")


def _apply_routing_limits(vehicle: Vehicle, fields: dict[str, Any]) -> None:
    for key in ROUTING_FIELDS:
        if key not in fields:
            continue
        value = fields[key]
        if key == "max_parcel_weight_kg":
            vehicle.max_parcel_weight_g = kg_to_grams(value) if value is not None else None
        elif key == "max_parcel_length_cm":
            vehicle.max_parcel_length_mm = cm_to_mm(value)
        else:
            setattr(vehicle, key, value)


def _repo(ctx: Ctx) -> TenantRepository:
    return TenantRepository(ctx.db, ctx.org_id)


def _like(term: str) -> str:
    return "%" + term.strip()[:100].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _active_dispatch_for(repo: TenantRepository, *, courier_id: uuid.UUID | None = None,
                         vehicle_id: uuid.UUID | None = None) -> Dispatch | None:
    column = Dispatch.courier_id if courier_id is not None else Dispatch.vehicle_id
    target = courier_id if courier_id is not None else vehicle_id
    return repo.db.scalar(repo.select(Dispatch, column == target, Dispatch.status.in_(DISPATCH_RESERVING_STATUSES)))


def _check_linked_user(ctx: Ctx, repo: TenantRepository, user_id: uuid.UUID | None, courier_id: uuid.UUID | None) -> None:
    if user_id is None:
        return
    member = ctx.db.scalar(select(OrganizationMembership.id).where(
        OrganizationMembership.organization_id == ctx.org_id, OrganizationMembership.user_id == user_id,
        OrganizationMembership.status == "active"))
    if member is None:
        # The linked login must already belong to THIS organization.
        raise ApiError(422, "user_not_member", "The linked user must be an active member of this organization",
                       [{"field": "user_id", "message": "Not an active member of this organization"}])
    clash = ctx.db.scalar(select(Courier.id).where(Courier.organization_id == ctx.org_id, Courier.user_id == user_id))
    if clash is not None and clash != courier_id:
        raise ApiError(409, "user_already_courier", "This user is already linked to another courier record")


# ------------------------------------------------------------------ couriers
def list_couriers(ctx: Ctx) -> dict[str, Any]:
    limit, offset = page_params(ctx, 50, 200)
    repo = _repo(ctx)
    stmt = repo.select(Courier)
    for key, column in (("availability", Courier.availability), ("employment_status", Courier.employment_status)):
        if ctx.query.get(key):
            stmt = stmt.where(column.in_(ctx.query[key].split(",")))
    if ctx.query.get("q"):
        like = _like(ctx.query["q"])
        stmt = stmt.where(or_(Courier.full_name.ilike(like, escape="\\"), Courier.phone.ilike(like, escape="\\"),
                              Courier.email.ilike(like, escape="\\")))
    rows = ctx.db.scalars(stmt.order_by(Courier.full_name, Courier.id).limit(limit).offset(offset)).all()
    return paged([courier_dict(c) for c in rows], repo.count(stmt), limit, offset)


def create_courier(ctx: Ctx) -> Result:
    req = ctx.body(CourierCreate)
    from .commercial import check_limit
    check_limit(ctx, "couriers")
    repo = _repo(ctx)
    _check_linked_user(ctx, repo, req.user_id, None)
    availability = req.availability if req.employment_status == "active" else "unavailable"
    courier = repo.add(Courier(id=uuid.uuid4(), full_name=req.full_name, phone=req.phone, email=req.email,
                               employment_type=req.employment_type, employment_status=req.employment_status,
                               availability=availability, user_id=req.user_id, notes=req.notes))
    ctx.db.flush()
    ctx.audit("courier.created", target_type="courier", target_id=courier.id)
    return Result(courier_dict(courier), 201)


def get_courier(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    courier = repo.require(Courier, ctx.path_uuid("courier_id"), "courier")
    active = _active_dispatch_for(repo, courier_id=courier.id)
    return {**courier_dict(courier), "active_dispatch": None if active is None else
            {"id": str(active.id), "reference": active.reference, "status": active.status}}


def update_courier(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(CourierUpdate)
    repo = _repo(ctx)
    courier = repo.require(Courier, ctx.path_uuid("courier_id"), "courier", lock=True)
    if courier.version != req.version:
        raise ApiError(409, "stale_version", "This courier was changed by someone else. Reload and try again.")
    fields = req.model_dump(exclude_unset=True, exclude={"version"})
    reserved = courier.availability in RESERVED_COURIER
    if reserved and (fields.get("availability") or fields.get("employment_status") not in (None, "active")):
        raise ApiError(409, "courier_on_dispatch", "Availability and employment status cannot change while the "
                                                   "courier is on an active dispatch")
    if "user_id" in fields:
        _check_linked_user(ctx, repo, req.user_id, courier.id)
        courier.user_id = req.user_id
    for key in ("full_name", "employment_type", "employment_status", "availability"):
        if fields.get(key) is not None:
            setattr(courier, key, fields[key])
    for key in ("phone", "email", "notes"):
        if key in fields:
            setattr(courier, key, fields[key])
    if courier.employment_status != "active" and not reserved:
        courier.availability = "unavailable"
    courier.version += 1
    ctx.audit("courier.updated", target_type="courier", target_id=courier.id, fields=sorted(fields))
    return courier_dict(courier)


def set_courier_availability(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(CourierAvailabilityUpdate)
    repo = _repo(ctx)
    courier = repo.require(Courier, ctx.path_uuid("courier_id"), "courier", lock=True)
    if courier.availability in RESERVED_COURIER:
        raise ApiError(409, "courier_on_dispatch", "Availability is managed by the active dispatch until it ends")
    if courier.employment_status != "active" and req.availability == "available":
        raise ApiError(409, "courier_inactive", "Only active couriers can be made available")
    courier.availability = req.availability
    courier.version += 1
    return courier_dict(courier)


# ------------------------------------------------------------------ vehicles
def list_vehicles(ctx: Ctx) -> dict[str, Any]:
    limit, offset = page_params(ctx, 50, 200)
    repo = _repo(ctx)
    stmt = repo.select(Vehicle)
    for key, column in (("availability", Vehicle.availability), ("status", Vehicle.status),
                        ("vehicle_type", Vehicle.vehicle_type)):
        if ctx.query.get(key):
            stmt = stmt.where(column.in_(ctx.query[key].split(",")))
    if ctx.query.get("q"):
        like = _like(ctx.query["q"])
        stmt = stmt.where(or_(Vehicle.registration_number.ilike(like, escape="\\"), Vehicle.make.ilike(like, escape="\\"),
                              Vehicle.model.ilike(like, escape="\\")))
    rows = ctx.db.scalars(stmt.order_by(Vehicle.registration_number).limit(limit).offset(offset)).all()
    return paged([vehicle_dict(v) for v in rows], repo.count(stmt), limit, offset)


def _registration_conflict(ctx: Ctx, registration: str, exclude: uuid.UUID | None) -> None:
    existing = ctx.db.scalar(select(Vehicle.id).where(Vehicle.organization_id == ctx.org_id,
                                                      Vehicle.registration_number == registration))
    if existing is not None and existing != exclude:
        raise ApiError(409, "duplicate_registration", "A vehicle with this registration already exists",
                       [{"field": "registration_number", "message": "Already registered in this organization"}])


def _flush_vehicle(ctx: Ctx) -> None:
    try:
        ctx.db.flush()
    except IntegrityError as exc:
        if "registration" in constraint_text(exc):
            raise ApiError(409, "duplicate_registration", "A vehicle with this registration already exists") from None
        raise


def create_vehicle(ctx: Ctx) -> Result:
    req = ctx.body(VehicleCreate)
    from .commercial import check_limit
    check_limit(ctx, "vehicles")
    _registration_conflict(ctx, req.registration_number, None)
    repo = _repo(ctx)
    vehicle = repo.add(Vehicle(id=uuid.uuid4(), registration_number=req.registration_number,
                               vehicle_type=req.vehicle_type, capacity_value=req.capacity_value,
                               capacity_unit=req.capacity_unit, make=req.make, model=req.model, status=req.status,
                               availability="available" if req.status == "active" else "unavailable",
                               maintenance_notes=req.maintenance_notes))
    _apply_routing_limits(vehicle, req.model_dump(include=set(ROUTING_FIELDS)))
    _flush_vehicle(ctx)
    ctx.audit("vehicle.created", target_type="vehicle", target_id=vehicle.id)
    return Result(vehicle_dict(vehicle), 201)


def get_vehicle(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    vehicle = repo.require(Vehicle, ctx.path_uuid("vehicle_id"), "vehicle")
    active = _active_dispatch_for(repo, vehicle_id=vehicle.id)
    return {**vehicle_dict(vehicle), "active_dispatch": None if active is None else
            {"id": str(active.id), "reference": active.reference, "status": active.status}}


def update_vehicle(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(VehicleUpdate)
    repo = _repo(ctx)
    vehicle = repo.require(Vehicle, ctx.path_uuid("vehicle_id"), "vehicle", lock=True)
    if vehicle.version != req.version:
        raise ApiError(409, "stale_version", "This vehicle was changed by someone else. Reload and try again.")
    fields = req.model_dump(exclude_unset=True, exclude={"version"})
    reserved = vehicle.availability in RESERVED_VEHICLE
    if reserved and (fields.get("status") not in (None, "active") or "capacity_value" in fields
                     or "capacity_unit" in fields):
        raise ApiError(409, "vehicle_on_dispatch", "Status and capacity cannot change while the vehicle is on an "
                                                   "active dispatch")
    if fields.get("registration_number"):
        _registration_conflict(ctx, fields["registration_number"], vehicle.id)
    for key in ("registration_number", "vehicle_type", "capacity_value", "capacity_unit", "status"):
        if fields.get(key) is not None:
            setattr(vehicle, key, fields[key])
    for key in ("make", "model", "maintenance_notes"):
        if key in fields:
            setattr(vehicle, key, fields[key])
    _apply_routing_limits(vehicle, fields)
    if not reserved:
        if vehicle.status != "active":
            vehicle.availability = "unavailable"
        elif "status" in fields and vehicle.availability == "unavailable":
            vehicle.availability = "available"
    vehicle.version += 1
    _flush_vehicle(ctx)
    ctx.audit("vehicle.updated", target_type="vehicle", target_id=vehicle.id, fields=sorted(fields))
    return vehicle_dict(vehicle)


def set_vehicle_availability(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(VehicleAvailabilityUpdate)
    repo = _repo(ctx)
    vehicle = repo.require(Vehicle, ctx.path_uuid("vehicle_id"), "vehicle", lock=True)
    if vehicle.availability in RESERVED_VEHICLE:
        raise ApiError(409, "vehicle_on_dispatch", "Availability is managed by the active dispatch until it ends")
    if vehicle.status != "active" and req.availability == "available":
        raise ApiError(409, "vehicle_inactive", "Vehicles in maintenance or retired cannot be made available")
    vehicle.availability = req.availability
    vehicle.version += 1
    return vehicle_dict(vehicle)
