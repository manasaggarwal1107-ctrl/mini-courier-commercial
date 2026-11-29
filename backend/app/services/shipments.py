"""Shipment, parcel and tracking-event application service (Phase 04)."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased

from ..api.framework import Ctx, Result, aware, iso, page_params, paged, utcnow
from ..db.tenancy import tracking_number_exists
from ..db.operations import Address, Dispatch, DispatchAssignment, Shipment, ShipmentEvent, ShipmentParcel
from ..domain.lifecycle import (SHIPMENT_EDITABLE, SHIPMENT_TRANSITIONS, ShipmentStatus, cm_to_mm, grams_to_kg,
                                kg_to_grams, mm_to_cm, new_tracking_number, shipment_transition_allowed,
                                shipment_transition_permission, tracking_number_valid)
from ..errors import ApiError, friendly_validation_errors
from ..repositories.tenant import TenantRepository
from ..schemas.operations import (AddressIn, BulkShipmentCreate, CancelRequest, ParcelIn, ParcelUpdate,
                                  ShipmentCreate, ShipmentTransition, ShipmentUpdate, TrackingEventCreate)

MAX_FUTURE_EVENT = timedelta(minutes=5)
WINDOW_FIELDS = ("pickup_window_start", "pickup_window_end", "delivery_window_start", "delivery_window_end")


# ---------------------------------------------------------------- serializers
def address_dict(a: Address) -> dict[str, Any]:
    return {"contact_name": a.contact_name, "company": a.company, "phone": a.phone, "email": a.email,
            "line1": a.line1, "line2": a.line2, "city": a.city, "region": a.region, "postal_code": a.postal_code,
            "country_code": a.country_code,
            "latitude": float(a.latitude) if a.latitude is not None else None,
            "longitude": float(a.longitude) if a.longitude is not None else None}


def parcel_dict(p: ShipmentParcel) -> dict[str, Any]:
    return {"id": str(p.id), "sequence": p.sequence, "package_type": p.package_type, "description": p.description,
            "weight_kg": grams_to_kg(p.weight_g), "length_cm": mm_to_cm(p.length_mm), "width_cm": mm_to_cm(p.width_mm),
            "height_cm": mm_to_cm(p.height_mm), "fragile": p.fragile, "handling_instructions": p.handling_instructions,
            "declared_value_minor": p.declared_value_minor, "updated_at": iso(p.updated_at)}


def event_dict(e: ShipmentEvent) -> dict[str, Any]:
    return {"id": str(e.id), "event_type": e.event_type, "status_from": e.status_from, "status_to": e.status_to,
            "occurred_at": iso(e.occurred_at), "recorded_at": iso(e.recorded_at), "location_text": e.location_text,
            "latitude": float(e.latitude) if e.latitude is not None else None,
            "longitude": float(e.longitude) if e.longitude is not None else None,
            "description": e.description, "source": e.source,
            "actor_user_id": str(e.actor_user_id) if e.actor_user_id else None}


def shipment_summary(s: Shipment, parcel_count: int = 0, weight_g: int = 0) -> dict[str, Any]:
    return {"id": str(s.id), "tracking_number": s.tracking_number, "reference": s.reference, "status": s.status,
            "service_type": s.service_type, "priority": s.priority,
            "sender": {"contact_name": s.sender.contact_name, "city": s.sender.city, "country_code": s.sender.country_code},
            "recipient": {"contact_name": s.recipient.contact_name, "city": s.recipient.city,
                          "country_code": s.recipient.country_code},
            "parcel_count": parcel_count, "total_weight_kg": grams_to_kg(weight_g),
            "customer_id": str(s.customer_id) if s.customer_id else None,
            "cancellation_requested": s.cancellation_requested_at is not None,
            "expected_delivery_at": iso(s.expected_delivery_at), "created_at": iso(s.created_at),
            "updated_at": iso(s.updated_at)}


def shipment_detail(repo: TenantRepository, s: Shipment) -> dict[str, Any]:
    parcels = list(repo.db.scalars(repo.select(ShipmentParcel, ShipmentParcel.shipment_id == s.id)
                                   .order_by(ShipmentParcel.sequence)))
    active = repo.db.execute(select(DispatchAssignment, Dispatch.reference, Dispatch.status)
                             .join(Dispatch, (Dispatch.id == DispatchAssignment.dispatch_id)
                                   & (Dispatch.organization_id == DispatchAssignment.organization_id))
                             .where(DispatchAssignment.organization_id == repo.organization_id,
                                    DispatchAssignment.shipment_id == s.id,
                                    DispatchAssignment.status == "active")).first()
    customer = None
    if s.customer_id is not None:
        from ..db.customers import Customer
        c = repo.get(Customer, s.customer_id)
        customer = {"id": str(c.id), "name": c.name, "customer_code": c.customer_code} if c else None
    return {**shipment_summary(s, len(parcels), sum(p.weight_g for p in parcels)),
            "customer": customer, "origin": s.origin,
            "cancellation_requested_at": iso(s.cancellation_requested_at),
            "cancellation_request_reason": s.cancellation_request_reason,
            "sender": address_dict(s.sender), "recipient": address_dict(s.recipient),
            "currency": s.currency, "declared_value_minor": s.declared_value_minor,
            "delivery_instructions": s.delivery_instructions, "expected_pickup_at": iso(s.expected_pickup_at),
            "picked_up_at": iso(s.picked_up_at), "delivered_at": iso(s.delivered_at),
            "cancelled_at": iso(s.cancelled_at), "cancellation_reason": s.cancellation_reason, "version": s.version,
            "pickup_window_start": iso(s.pickup_window_start), "pickup_window_end": iso(s.pickup_window_end),
            "delivery_window_start": iso(s.delivery_window_start), "delivery_window_end": iso(s.delivery_window_end),
            "editable": s.status in SHIPMENT_EDITABLE,
            "allowed_transitions": sorted(str(t) for t in SHIPMENT_TRANSITIONS[ShipmentStatus(s.status)]),
            "parcels": [parcel_dict(p) for p in parcels],
            "dispatch": None if active is None else {"dispatch_id": str(active[0].dispatch_id), "reference": active[1],
                                                     "status": active[2]}}


# ------------------------------------------------------------------- helpers
def _repo(ctx: Ctx) -> TenantRepository:
    return TenantRepository(ctx.db, ctx.org_id)


def _new_address(repo: TenantRepository, data: AddressIn) -> Address:
    return repo.add(Address(id=uuid.uuid4(), **data.model_dump()))


def _apply_address(address: Address, data: AddressIn) -> None:
    for key, value in data.model_dump().items():
        setattr(address, key, value)


def _new_parcel(repo: TenantRepository, shipment: Shipment, data: ParcelIn, sequence: int) -> ShipmentParcel:
    return repo.add(ShipmentParcel(
        shipment_id=shipment.id, sequence=sequence, package_type=data.package_type, description=data.description,
        weight_g=kg_to_grams(data.weight_kg), length_mm=cm_to_mm(data.length_cm), width_mm=cm_to_mm(data.width_cm),
        height_mm=cm_to_mm(data.height_cm), fragile=data.fragile, handling_instructions=data.handling_instructions,
        declared_value_minor=data.declared_value_minor))


def record_event(ctx: Ctx, repo: TenantRepository, shipment: Shipment, event_type: str, *,
                 status_from: str | None = None, status_to: str | None = None,
                 occurred_at: datetime | None = None, description: str | None = None,
                 location_text: str | None = None, latitude: Any = None, longitude: Any = None,
                 source: str = "user", details: dict | None = None, dispatch_id: uuid.UUID | None = None,
                 dispatch_stop_id: uuid.UUID | None = None) -> ShipmentEvent:
    now = utcnow()
    if occurred_at is not None and occurred_at > now + MAX_FUTURE_EVENT:
        raise ApiError(422, "invalid_occurred_at", "Event time cannot be in the future")
    return repo.add(ShipmentEvent(
        shipment_id=shipment.id, event_type=event_type, status_from=status_from, status_to=status_to,
        occurred_at=occurred_at or now, recorded_at=now, description=description, location_text=location_text,
        latitude=latitude, longitude=longitude, actor_user_id=ctx.user.id if ctx.user else None,
        source=source, details=details or {}, dispatch_id=dispatch_id, dispatch_stop_id=dispatch_stop_id))


def _load(ctx: Ctx, *, lock: bool = False) -> tuple[TenantRepository, Shipment]:
    repo = _repo(ctx)
    return repo, repo.require(Shipment, ctx.path_uuid("shipment_id"), "shipment", lock=lock)


def _require_editable(shipment: Shipment) -> None:
    if shipment.status not in SHIPMENT_EDITABLE:
        raise ApiError(409, "shipment_locked",
                       f"Shipment details cannot be changed once it is {shipment.status.replace('_', ' ')}")


def _check_version(shipment: Shipment, version: int) -> None:
    if shipment.version != version:
        raise ApiError(409, "stale_version", "This shipment was changed by someone else. Reload and try again.")


def has_active_assignment(repo: TenantRepository, shipment_id: uuid.UUID) -> bool:
    return repo.db.scalar(select(DispatchAssignment.id).where(
        DispatchAssignment.organization_id == repo.organization_id,
        DispatchAssignment.shipment_id == shipment_id, DispatchAssignment.status == "active")) is not None


# ---------------------------------------------------------------- workflows
def _customer_ref(repo: TenantRepository, customer_id: uuid.UUID | None) -> uuid.UUID | None:
    if customer_id is None:
        return None
    from ..db.customers import Customer
    customer = repo.require(Customer, customer_id, "customer")
    if customer.status != "active":
        raise ApiError(409, "customer_inactive", "Shipments can only be booked for active customers")
    return customer.id


def _create(ctx: Ctx, repo: TenantRepository, req: ShipmentCreate, *, source: str = "user",
            origin: str = "staff", status: str | None = None, customer_id: uuid.UUID | None = None) -> Shipment:
    from . import commercial
    commercial.check_limit(ctx, "shipments_per_month")          # Phase 15 plan limit (server-side)
    defaults = (ctx.organization.settings or {}) if ctx.organization else {}
    owner = customer_id if customer_id is not None else _customer_ref(repo, req.customer_id)
    sender, recipient = _new_address(repo, req.sender), _new_address(repo, req.recipient)
    shipment = None
    for _attempt in range(5):
        candidate = new_tracking_number()
        if not tracking_number_exists(ctx.db, candidate):   # global check (RLS would scope a plain SELECT to this tenant)
            shipment = Shipment(id=uuid.uuid4(), tracking_number=candidate)
            break
    if shipment is None:  # pragma: no cover - 2^55 space makes this practically unreachable
        raise ApiError(503, "tracking_number_exhausted", "Could not allocate a tracking number; retry")
    shipment.reference = req.reference
    shipment.sender_address_id, shipment.recipient_address_id = sender.id, recipient.id
    shipment.service_type = req.service_type or defaults.get("default_service_type", "standard")
    shipment.priority = req.priority or "normal"
    shipment.currency = req.currency or defaults.get("default_currency", "INR")
    shipment.declared_value_minor = req.declared_value_minor
    shipment.delivery_instructions = req.delivery_instructions
    shipment.expected_pickup_at, shipment.expected_delivery_at = req.expected_pickup_at, req.expected_delivery_at
    for key in WINDOW_FIELDS:
        setattr(shipment, key, getattr(req, key))
    shipment.status = status or (ShipmentStatus.CREATED if req.submit else ShipmentStatus.DRAFT)
    shipment.created_by_user_id = ctx.user.id if ctx.user else None
    shipment.customer_id, shipment.origin = owner, origin
    repo.add(shipment)
    ctx.db.flush()
    for index, parcel in enumerate(req.parcels, start=1):
        _new_parcel(repo, shipment, parcel, index)
    # Metering is idempotent per shipment id: a replayed/idempotent request never counts twice.
    commercial.record_usage(ctx.db, ctx.org_id, "shipments", f"shipment:{shipment.id}")
    from .integrations import emit_event
    emit_event(ctx.db, ctx.org_id, "shipment.created", {"shipment_id": str(shipment.id),
               "tracking_number": shipment.tracking_number, "status": shipment.status})
    record_event(ctx, repo, shipment, "shipment_created", status_to=shipment.status, source=source,
                 description="Shipment requested by customer" if shipment.status == ShipmentStatus.REQUESTED else
                 "Shipment created" + (" and submitted" if req.submit else " as draft"))
    ctx.db.flush()
    if shipment.status == ShipmentStatus.CREATED:
        from .finance import auto_price
        auto_price(ctx, repo, shipment)
    return shipment


def create_shipment(ctx: Ctx) -> Result:
    """Create a shipment. An optional ``Idempotency-Key`` header makes client retries safe: a replay
    returns the original response instead of creating (and metering) a second shipment."""
    from ..api.idempotency import header_key, run_idempotent
    repo = _repo(ctx)
    req = ctx.body(ShipmentCreate)

    def effect() -> Result:
        shipment = _create(ctx, repo, req)
        ctx.db.refresh(shipment)
        return Result(shipment_detail(repo, shipment), 201)
    return run_idempotent(ctx, "shipments.create", header_key(ctx), req.model_dump(mode="json"), effect, required=False)


def bulk_create(ctx: Ctx) -> Result:
    """All-or-nothing bulk creation with per-record validation errors."""
    ctx.rate_limit(f"bulk-shipments:org:{ctx.org_id}", 30, 3600)
    req = ctx.body(BulkShipmentCreate)
    parsed: list[ShipmentCreate] = []
    errors: list[dict[str, Any]] = []
    for index, raw in enumerate(req.shipments):
        try:
            parsed.append(ShipmentCreate.model_validate(raw))
        except ValidationError as exc:
            errors.append({"index": index, "errors": friendly_validation_errors(exc)})
    if errors:
        raise ApiError(422, "bulk_validation_failed",
                       f"{len(errors)} of {len(req.shipments)} shipment(s) are invalid; nothing was created", errors)
    repo = _repo(ctx)
    created = [_create(ctx, repo, item, source="user", origin="bulk") for item in parsed]
    ctx.audit("shipments.bulk_created", target_type="shipment", count=len(created))
    return Result({"created": [{"index": i, "id": str(s.id), "tracking_number": s.tracking_number, "status": s.status}
                               for i, s in enumerate(created)], "count": len(created)}, 201)


def list_shipments(ctx: Ctx) -> dict[str, Any]:
    limit, offset = page_params(ctx)
    repo = _repo(ctx)
    recipient = aliased(Address)
    stmt = repo.select(Shipment).join(recipient, (recipient.id == Shipment.recipient_address_id)
                                      & (recipient.organization_id == Shipment.organization_id))
    q = ctx.query
    if q.get("status"):
        statuses = [s for s in q["status"].split(",") if s]
        invalid = [s for s in statuses if s not in ShipmentStatus.__members__.values()]
        if invalid:
            raise ApiError(422, "validation_error", f"Unknown status filter: {', '.join(invalid)}")
        stmt = stmt.where(Shipment.status.in_(statuses))
    for key, column in (("service_type", Shipment.service_type), ("priority", Shipment.priority)):
        if q.get(key):
            stmt = stmt.where(column == q[key])
    for key, column, op in (("created_from", Shipment.created_at, "ge"), ("created_to", Shipment.created_at, "lt"),
                            ("expected_delivery_from", Shipment.expected_delivery_at, "ge"),
                            ("expected_delivery_to", Shipment.expected_delivery_at, "lt")):
        if q.get(key):
            value = _parse_date(q[key], key, end=op == "lt")
            stmt = stmt.where(column >= value if op == "ge" else column < value)
    if q.get("q"):
        term = q["q"].strip()[:100]
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{escaped}%"
        stmt = stmt.where(or_(Shipment.tracking_number.ilike(like, escape="\\"), Shipment.reference.ilike(like, escape="\\"),
                              recipient.contact_name.ilike(like, escape="\\"), recipient.city.ilike(like, escape="\\"),
                              recipient.postal_code.ilike(like, escape="\\")))
    if q.get("customer_id"):
        try:
            stmt = stmt.where(Shipment.customer_id == uuid.UUID(q["customer_id"]))
        except ValueError:
            raise ApiError(422, "validation_error", "customer_id must be a UUID") from None
    if q.get("cancellation_requested") == "true":
        stmt = stmt.where(Shipment.cancellation_requested_at.is_not(None),
                          Shipment.status.not_in(["cancelled", "delivered", "returned"]))
    if q.get("unassigned") == "true":
        active = select(DispatchAssignment.shipment_id).where(DispatchAssignment.organization_id == ctx.org_id,
                                                              DispatchAssignment.status == "active")
        stmt = stmt.where(Shipment.id.not_in(active))
    total = repo.count(stmt)
    rows = list(ctx.db.scalars(stmt.order_by(Shipment.created_at.desc(), Shipment.id).limit(limit).offset(offset)).unique())
    stats = {}
    if rows:
        stats = {sid: (count, weight) for sid, count, weight in ctx.db.execute(
            select(ShipmentParcel.shipment_id, func.count(), func.coalesce(func.sum(ShipmentParcel.weight_g), 0))
            .where(ShipmentParcel.organization_id == ctx.org_id, ShipmentParcel.shipment_id.in_([r.id for r in rows]))
            .group_by(ShipmentParcel.shipment_id))}
    return paged([shipment_summary(r, *stats.get(r.id, (0, 0))) for r in rows], total, limit, offset)


def _parse_date(value: str, field: str, *, end: bool) -> datetime:
    from datetime import timezone
    try:
        if len(value) == 10:
            parsed = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return parsed + timedelta(days=1) if end else parsed
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        raise ApiError(422, "validation_error", f"{field} must be YYYY-MM-DD or an ISO 8601 timestamp") from None


def get_shipment(ctx: Ctx) -> dict[str, Any]:
    repo, shipment = _load(ctx)
    return shipment_detail(repo, shipment)


def get_by_tracking(ctx: Ctx) -> dict[str, Any]:
    number = str(ctx.path_params.get("tracking_number", "")).strip().upper()
    if not tracking_number_valid(number):
        raise ApiError(404, "shipment_not_found", "Shipment not found")
    repo = _repo(ctx)
    shipment = ctx.db.scalar(repo.select(Shipment, Shipment.tracking_number == number))
    if shipment is None:
        raise ApiError(404, "shipment_not_found", "Shipment not found")
    return shipment_detail(repo, shipment)


def update_shipment(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(ShipmentUpdate)
    repo, shipment = _load(ctx, lock=True)
    _check_version(shipment, req.version)
    _require_editable(shipment)
    fields = req.model_dump(exclude_unset=True, exclude={"version", "sender", "recipient"})
    if "customer_id" in fields:
        shipment.customer_id = _customer_ref(repo, fields.pop("customer_id"))
        fields["customer"] = True
    if req.sender is not None:
        _apply_address(repo.require(Address, shipment.sender_address_id, "address"), req.sender)
        fields["sender"] = True
    if req.recipient is not None:
        _apply_address(repo.require(Address, shipment.recipient_address_id, "address"), req.recipient)
        fields["recipient"] = True
    for key in ("reference", "service_type", "priority", "currency", "declared_value_minor",
                "delivery_instructions", "expected_pickup_at", "expected_delivery_at", *WINDOW_FIELDS):
        if key in fields:
            if key in {"service_type", "priority", "currency"} and fields[key] is None:
                continue
            setattr(shipment, key, fields[key])
    pickup, delivery = aware(shipment.expected_pickup_at), aware(shipment.expected_delivery_at)
    if pickup and delivery and delivery < pickup:
        raise ApiError(422, "validation_error", "Expected delivery cannot be before expected pickup")
    for start, end, label in (("pickup_window_start", "pickup_window_end", "Pickup"),
                              ("delivery_window_start", "delivery_window_end", "Delivery")):
        s_val, e_val = aware(getattr(shipment, start)), aware(getattr(shipment, end))
        if s_val and e_val and e_val < s_val:
            raise ApiError(422, "validation_error", f"{label} window end cannot be before its start")
    shipment.version += 1
    record_event(ctx, repo, shipment, "details_updated", description="Shipment details updated",
                 details={"fields": sorted(fields)})
    ctx.db.flush()
    ctx.db.refresh(shipment)
    return shipment_detail(repo, shipment)


def apply_transition(ctx: Ctx, repo: TenantRepository, shipment: Shipment, target: str, *,
                     occurred_at: datetime | None = None, description: str | None = None,
                     location_text: str | None = None, latitude: Any = None, longitude: Any = None,
                     reason: str | None = None, source: str = "user", check_permission: bool = True,
                     dispatch_id: uuid.UUID | None = None, dispatch_stop_id: uuid.UUID | None = None,
                     details: dict | None = None) -> None:
    if check_permission:
        ctx.require(shipment_transition_permission(target))
    if not shipment_transition_allowed(shipment.status, target):
        raise ApiError(409, "invalid_transition",
                       f"A shipment cannot move from {shipment.status.replace('_', ' ')} to {target.replace('_', ' ')}",
                       {"from": shipment.status, "to": target,
                        "allowed": sorted(str(t) for t in SHIPMENT_TRANSITIONS[ShipmentStatus(shipment.status)])})
    when = occurred_at or utcnow()
    if target == ShipmentStatus.CREATED:
        parcels = repo.count(repo.select(ShipmentParcel, ShipmentParcel.shipment_id == shipment.id))
        if parcels == 0:
            raise ApiError(409, "no_parcels", "Add at least one parcel before submitting the shipment")
    if target == ShipmentStatus.CANCELLED:
        if not reason:
            raise ApiError(422, "reason_required", "A cancellation reason is required")
        if has_active_assignment(repo, shipment.id):
            raise ApiError(409, "shipment_dispatched", "Remove the shipment from its dispatch before cancelling it")
        shipment.cancelled_at, shipment.cancellation_reason = when, reason
    if target == ShipmentStatus.PICKED_UP:
        shipment.picked_up_at = when
    if target == ShipmentStatus.DELIVERED:
        shipment.delivered_at = when
    previous = shipment.status
    shipment.status = target
    shipment.version += 1
    event = record_event(ctx, repo, shipment, "status_changed", status_from=previous, status_to=target,
                         occurred_at=when, description=description or reason, location_text=location_text,
                         latitude=latitude, longitude=longitude, source=source, dispatch_id=dispatch_id,
                         dispatch_stop_id=dispatch_stop_id, details=details)
    from .customers import enqueue_status_notification
    ctx.db.flush()
    enqueue_status_notification(ctx, shipment, event.id)
    from .integrations import emit_event
    emit_event(ctx.db, shipment.organization_id, "shipment.status_changed", {
        "shipment_id": str(shipment.id), "tracking_number": shipment.tracking_number,
        "status_from": previous, "status_to": target, "occurred_at": iso(when)})
    if target == ShipmentStatus.CREATED:
        from .finance import auto_price
        auto_price(ctx, repo, shipment)


def transition_shipment(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(ShipmentTransition)
    repo, shipment = _load(ctx, lock=True)
    apply_transition(ctx, repo, shipment, req.status, occurred_at=req.occurred_at, description=req.description,
                     location_text=req.location_text, latitude=req.latitude, longitude=req.longitude,
                     reason=req.reason)
    ctx.db.flush()
    ctx.db.refresh(shipment)
    return shipment_detail(repo, shipment)


def cancel_shipment(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(CancelRequest)
    repo, shipment = _load(ctx, lock=True)
    apply_transition(ctx, repo, shipment, ShipmentStatus.CANCELLED, reason=req.reason)
    ctx.db.flush()
    ctx.db.refresh(shipment)
    return shipment_detail(repo, shipment)


def list_events(ctx: Ctx) -> dict[str, Any]:
    repo, shipment = _load(ctx)
    limit, offset = page_params(ctx, 100, 500)
    stmt = repo.select(ShipmentEvent, ShipmentEvent.shipment_id == shipment.id)
    rows = ctx.db.scalars(stmt.order_by(ShipmentEvent.occurred_at.desc(), ShipmentEvent.recorded_at.desc())
                          .limit(limit).offset(offset)).all()
    return paged([event_dict(e) for e in rows], repo.count(stmt), limit, offset)


def add_event(ctx: Ctx) -> Result:
    req = ctx.body(TrackingEventCreate)
    repo, shipment = _load(ctx, lock=True)
    if shipment.status in {ShipmentStatus.DRAFT, ShipmentStatus.CANCELLED}:
        raise ApiError(409, "tracking_not_active", "Tracking events cannot be added to draft or cancelled shipments")
    event = record_event(ctx, repo, shipment, req.event_type, occurred_at=req.occurred_at, description=req.description,
                         location_text=req.location_text, latitude=req.latitude, longitude=req.longitude)
    ctx.db.flush()
    return Result(event_dict(event), 201)


def list_parcels(ctx: Ctx) -> dict[str, Any]:
    repo, shipment = _load(ctx)
    rows = ctx.db.scalars(repo.select(ShipmentParcel, ShipmentParcel.shipment_id == shipment.id)
                          .order_by(ShipmentParcel.sequence)).all()
    return {"items": [parcel_dict(p) for p in rows]}


def add_parcel(ctx: Ctx) -> Result:
    req = ctx.body(ParcelIn)
    repo, shipment = _load(ctx, lock=True)
    _require_editable(shipment)
    existing = ctx.db.scalar(select(func.max(ShipmentParcel.sequence)).where(
        ShipmentParcel.organization_id == ctx.org_id, ShipmentParcel.shipment_id == shipment.id)) or 0
    if existing >= 100:
        raise ApiError(409, "too_many_parcels", "A shipment can contain at most 100 parcels")
    parcel = _new_parcel(repo, shipment, req, existing + 1)
    shipment.version += 1
    record_event(ctx, repo, shipment, "parcel_added", description=f"Parcel {existing + 1} added")
    ctx.db.flush()
    return Result(parcel_dict(parcel), 201)


def _load_parcel(ctx: Ctx, repo: TenantRepository, shipment: Shipment) -> ShipmentParcel:
    parcel = ctx.db.scalar(repo.select(ShipmentParcel, ShipmentParcel.id == ctx.path_uuid("parcel_id"),
                                       ShipmentParcel.shipment_id == shipment.id))
    if parcel is None:
        raise ApiError(404, "parcel_not_found", "Parcel not found")
    return parcel


def update_parcel(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(ParcelUpdate)
    repo, shipment = _load(ctx, lock=True)
    _require_editable(shipment)
    parcel = _load_parcel(ctx, repo, shipment)
    fields = req.model_dump(exclude_unset=True)
    if "weight_kg" in fields and fields["weight_kg"] is not None:
        parcel.weight_g = kg_to_grams(fields["weight_kg"])
    if {"length_cm", "width_cm", "height_cm"} & fields.keys():
        parcel.length_mm, parcel.width_mm, parcel.height_mm = (cm_to_mm(req.length_cm), cm_to_mm(req.width_cm),
                                                               cm_to_mm(req.height_cm))
    for key in ("package_type", "fragile"):
        if fields.get(key) is not None:
            setattr(parcel, key, fields[key])
    for key in ("description", "handling_instructions", "declared_value_minor"):
        if key in fields:
            setattr(parcel, key, fields[key])
    shipment.version += 1
    record_event(ctx, repo, shipment, "parcel_updated", description=f"Parcel {parcel.sequence} updated")
    ctx.db.flush()
    return parcel_dict(parcel)


def delete_parcel(ctx: Ctx) -> dict[str, Any]:
    repo, shipment = _load(ctx, lock=True)
    _require_editable(shipment)
    parcel = _load_parcel(ctx, repo, shipment)
    remaining = repo.count(repo.select(ShipmentParcel, ShipmentParcel.shipment_id == shipment.id)) - 1
    if remaining < 1 and shipment.status != ShipmentStatus.DRAFT:
        raise ApiError(409, "last_parcel", "A submitted shipment must keep at least one parcel")
    ctx.db.delete(parcel)
    shipment.version += 1
    record_event(ctx, repo, shipment, "parcel_removed", description=f"Parcel {parcel.sequence} removed")
    return {"ok": True}


def options(_: Ctx) -> dict[str, Any]:
    return {"statuses": [s.value for s in ShipmentStatus],
            "transitions": {s.value: sorted(t.value for t in nxt) for s, nxt in SHIPMENT_TRANSITIONS.items()},
            "service_types": ["standard", "express", "same_day", "economy"],
            "priorities": ["low", "normal", "high", "urgent"],
            "package_types": ["envelope", "box", "pallet", "tube", "bag", "other"],
            "tracking_event_types": ["note", "scan", "location_update", "exception", "delivery_attempt",
                                     "customer_contact"]}

