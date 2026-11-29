"""Courier delivery operations (Phase 07).

Access model: the caller must hold ``courier.operate`` in the organization AND be
linked to an active courier profile there. Every dispatch, stop and shipment is
then reachable only through a dispatch assigned to THAT courier; anything else is
indistinguishable from "not found". Couriers no longer have organization-wide
shipment or dispatch permissions.

Event semantics:
* Every action requires an idempotency key; replays return the stored result.
* ``occurred_at`` is the device time. If ``device_sent_at`` is supplied and the
  device clock differs from the server by more than 120 s, ``occurred_at`` is
  shifted by the measured skew and both values are kept in event details.
  Events more than 5 minutes in the future or 7 days in the past are rejected.
* ``recorded_at`` (server receipt) is always stored separately.
* State changes apply in server arrival order under row locks. ``/sync``
  batches are first sorted by effective ``occurred_at`` so out-of-order uploads
  replay in real-world order; each item is applied in its own savepoint and
  reported individually.
* A late ``arrive`` for a stop that is already completed back-fills the missing
  arrival time (flagged ``late``) instead of failing; any other action that no
  longer fits the current state is rejected with a 409 and changes nothing.
"""
from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Optional

from pydantic import ValidationError
from sqlalchemy import func, select

from ..api.framework import Ctx, Result, aware, iso, utcnow
from ..api.idempotency import header_key, run_idempotent
from ..core.storage import digest, sniff_image
from ..db.operations import Courier, Dispatch, Shipment, ShipmentEvent, ShipmentParcel, Vehicle
from ..db.routing import DispatchStop
from ..db.tracking import DeliveryProof, DispatchEvent, OperationalException, StoredObject
from ..domain.lifecycle import DispatchStatus, ShipmentStatus, shipment_transition_allowed
from ..errors import ApiError, friendly_validation_errors
from ..repositories.tenant import TenantRepository
from ..schemas.tracking import CourierAction, CourierSync, ProofUpload
from .dispatch import apply_dispatch_transition
from .route_state import live_stops
from .shipments import apply_transition

MAX_FUTURE = timedelta(minutes=5)
MAX_PAST = timedelta(days=7)
SKEW_THRESHOLD_S = 120
MAX_FAILED_ATTEMPTS = 3
FAILURE_EXCEPTION = {"recipient_unavailable": "recipient_unavailable", "address_not_found": "address_issue",
                     "refused": "refused", "access_denied": "address_issue", "damaged": "damaged",
                     "not_attempted": "delay", "other": "other"}
RESOLVED_STOP = {"completed", "failed", "skipped"}


# ------------------------------------------------------------------ access
def _repo(ctx: Ctx) -> TenantRepository:
    return TenantRepository(ctx.db, ctx.org_id)


def current_courier(ctx: Ctx, repo: TenantRepository) -> Courier:
    courier = ctx.db.scalar(repo.select(Courier, Courier.user_id == ctx.user_id))
    if courier is None or courier.employment_status != "active":
        raise ApiError(403, "not_a_courier", "Your account is not linked to an active courier profile in this "
                                             "organization")
    return courier


def _my_dispatch(ctx: Ctx, repo: TenantRepository, courier: Courier, *, lock: bool = False) -> Dispatch:
    dispatch = repo.get(Dispatch, ctx.path_uuid("dispatch_id"), lock=lock)
    if dispatch is None or dispatch.courier_id != courier.id or dispatch.status in {"draft", "planned", "cancelled"}:
        raise ApiError(404, "dispatch_not_found", "Dispatch not found")
    return dispatch


# ---------------------------------------------------------------- serializers
def _stop_view(stop: DispatchStop, shipment: Shipment, parcels: tuple[int, int]) -> dict[str, Any]:
    """Minimum information a courier needs to perform the stop (no email, no declared value, no billing)."""
    address = shipment.sender if stop.stop_type == "pickup" else shipment.recipient
    return {"id": str(stop.id), "sequence": stop.sequence, "stop_type": stop.stop_type, "status": stop.status,
            "version": stop.version, "planned_arrival_at": iso(stop.planned_arrival_at),
            "planned_departure_at": iso(stop.planned_departure_at), "actual_arrival_at": iso(stop.actual_arrival_at),
            "actual_departure_at": iso(stop.actual_departure_at), "failure_reason": stop.failure_reason,
            "shipment": {"id": str(shipment.id), "tracking_number": shipment.tracking_number,
                         "status": shipment.status, "priority": shipment.priority,
                         "parcel_count": parcels[0], "total_weight_kg": parcels[1] / 1000,
                         "delivery_instructions": shipment.delivery_instructions if stop.stop_type == "delivery" else None},
            "contact": {"name": address.contact_name, "phone": address.phone, "company": address.company},
            "address": {"line1": address.line1, "line2": address.line2, "city": address.city,
                        "postal_code": address.postal_code, "country_code": address.country_code,
                        "latitude": float(address.latitude) if address.latitude is not None else None,
                        "longitude": float(address.longitude) if address.longitude is not None else None}}


def _run_view(ctx: Ctx, repo: TenantRepository, d: Dispatch) -> dict[str, Any]:
    vehicle = repo.get(Vehicle, d.vehicle_id) if d.vehicle_id else None
    stops = live_stops(repo, d.id)
    shipments = {s.id: s for s in repo.get_many(Shipment, {s.shipment_id for s in stops})}
    stats = dict(((sid, (n, w)) for sid, n, w in ctx.db.execute(
        select(ShipmentParcel.shipment_id, func.count(), func.coalesce(func.sum(ShipmentParcel.weight_g), 0))
        .where(ShipmentParcel.organization_id == ctx.org_id, ShipmentParcel.shipment_id.in_(list(shipments)))
        .group_by(ShipmentParcel.shipment_id)))) if shipments else {}
    return {"id": str(d.id), "reference": d.reference, "status": d.status,
            "planned_departure_at": iso(d.planned_departure_at), "actual_departure_at": iso(d.actual_departure_at),
            "completed_at": iso(d.completed_at), "version": d.version,
            "vehicle": {"registration_number": vehicle.registration_number,
                        "vehicle_type": vehicle.vehicle_type} if vehicle else None,
            "has_route": bool(stops),
            "progress": {"total": len(stops), "resolved": sum(1 for s in stops if s.status in RESOLVED_STOP)},
            "stops": [_stop_view(s, shipments[s.shipment_id], stats.get(s.shipment_id, (0, 0))) for s in stops]}


# ----------------------------------------------------------------- reading
def my_profile(ctx: Ctx) -> dict[str, Any]:
    courier = current_courier(ctx, _repo(ctx))
    return {"id": str(courier.id), "full_name": courier.full_name, "availability": courier.availability}


def my_dispatches(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    courier = current_courier(ctx, repo)
    recent = utcnow() - timedelta(days=7)
    rows = ctx.db.scalars(repo.select(Dispatch, Dispatch.courier_id == courier.id).where(
        Dispatch.status.in_(["assigned", "ready", "in_progress"])
        | ((Dispatch.status == "completed") & (Dispatch.completed_at >= recent)))
        .order_by(Dispatch.planned_departure_at.asc().nulls_last(), Dispatch.reference)).all()
    out = []
    for d in rows:
        stops = live_stops(repo, d.id)
        out.append({"id": str(d.id), "reference": d.reference, "status": d.status,
                    "planned_departure_at": iso(d.planned_departure_at), "has_route": bool(stops),
                    "progress": {"total": len(stops), "resolved": sum(1 for s in stops if s.status in RESOLVED_STOP)}})
    return {"items": out}


def my_dispatch(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    return _run_view(ctx, repo, _my_dispatch(ctx, repo, current_courier(ctx, repo)))


# ----------------------------------------------------------------- actions
def effective_time(occurred_at: Optional[datetime], device_sent_at: Optional[datetime],
                   now: datetime) -> tuple[datetime, dict[str, Any]]:
    if occurred_at is None:
        return now, {}
    details: dict[str, Any] = {}
    if device_sent_at is not None:
        skew = (now - device_sent_at).total_seconds()
        if abs(skew) > SKEW_THRESHOLD_S:
            details = {"reported_occurred_at": iso(occurred_at), "device_sent_at": iso(device_sent_at),
                       "clock_skew_s": round(skew), "skew_corrected": True}
            occurred_at = occurred_at + timedelta(seconds=skew)
    if occurred_at > now + MAX_FUTURE:
        raise ApiError(422, "invalid_occurred_at", "Event time is in the future (check the device clock)")
    if occurred_at < now - MAX_PAST:
        raise ApiError(422, "event_too_old", "Events older than 7 days cannot be recorded through the courier app")
    return occurred_at, details


def _dispatch_event(ctx: Ctx, repo: TenantRepository, d: Dispatch, event_type: str, when: datetime,
                    a: CourierAction, *, stop: Optional[DispatchStop] = None, shipment_id: Any = None,
                    details: Optional[dict] = None) -> None:
    repo.add(DispatchEvent(dispatch_id=d.id, dispatch_stop_id=stop.id if stop else None,
                           shipment_id=shipment_id or (stop.shipment_id if stop else None), event_type=event_type,
                           occurred_at=when, recorded_at=utcnow(), latitude=a.latitude, longitude=a.longitude,
                           actor_user_id=ctx.user_id, source="courier", idempotency_key=a.idempotency_key,
                           details={k: v for k, v in (details or {}).items() if v is not None}))


def _stop(ctx: Ctx, repo: TenantRepository, d: Dispatch, stop_id: uuid.UUID) -> DispatchStop:
    stop = ctx.db.scalar(repo.select(DispatchStop, DispatchStop.id == stop_id, DispatchStop.dispatch_id == d.id,
                                     DispatchStop.status != "superseded").with_for_update(of=DispatchStop))
    if stop is None:
        raise ApiError(404, "stop_not_found", "Stop not found on this dispatch")
    return stop


def _require_running(d: Dispatch) -> None:
    if d.status != DispatchStatus.IN_PROGRESS:
        raise ApiError(409, "run_not_started", "Start the run before recording stop events")


def _transition(ctx: Ctx, repo: TenantRepository, shipment: Shipment, target: str, when: datetime,
                a: CourierAction, d: Dispatch, stop: DispatchStop, description: str, details: dict,
                reason: Optional[str] = None) -> None:
    apply_transition(ctx, repo, shipment, target, occurred_at=when, description=description, reason=reason,
                     latitude=a.latitude, longitude=a.longitude, source="courier", check_permission=False,
                     dispatch_id=d.id, dispatch_stop_id=stop.id, details=details or None)


def _proof_object(ctx: Ctx, repo: TenantRepository, object_id: Optional[uuid.UUID], purpose: str) -> Optional[uuid.UUID]:
    if object_id is None:
        return None
    obj = repo.get(StoredObject, object_id)
    if obj is None or obj.uploaded_by_user_id != ctx.user_id or obj.purpose != purpose:
        raise ApiError(404, "file_not_found", "Proof file not found")
    used = ctx.db.scalar(repo.select(DeliveryProof).where(
        (DeliveryProof.signature_object_id == object_id) | (DeliveryProof.photo_object_id == object_id)))
    if used is not None:
        raise ApiError(409, "file_already_used", "This proof file is already attached to another delivery")
    return obj.id


def _apply(ctx: Ctx, repo: TenantRepository, courier: Courier, d: Dispatch, a: CourierAction) -> dict[str, Any]:
    now = utcnow()
    when, skew = effective_time(a.occurred_at, a.device_sent_at, now)
    outcome: dict[str, Any] = {"action": a.action, "occurred_at": iso(when), "recorded_at": iso(now)}
    if skew:
        outcome["clock_skew"] = skew

    if a.action == "start_run":
        if d.status == DispatchStatus.IN_PROGRESS:
            raise ApiError(409, "already_started", "This run has already started")
        if d.status not in {DispatchStatus.ASSIGNED, DispatchStatus.READY}:
            raise ApiError(409, "run_not_startable", f"A {d.status.replace('_', ' ')} dispatch cannot be started")
        if not live_stops(repo, d.id):
            raise ApiError(409, "no_route", "The dispatcher has not accepted a route for this dispatch yet")
        if d.status == DispatchStatus.ASSIGNED:
            apply_dispatch_transition(ctx, repo, d, "ready", source="courier")
        apply_dispatch_transition(ctx, repo, d, "in_progress", source="courier")
        d.actual_departure_at = when
        _dispatch_event(ctx, repo, d, "run_started", when, a, details=skew)
        return outcome

    if a.action == "report_exception":
        stop = _stop(ctx, repo, d, a.stop_id) if a.stop_id else None
        exc = repo.add(OperationalException(exception_type=a.exception_type, severity="medium", status="open",
                                            shipment_id=stop.shipment_id if stop else None, dispatch_id=d.id,
                                            dispatch_stop_id=stop.id if stop else None, description=a.notes,
                                            reported_by_user_id=ctx.user_id, created_at=now))
        ctx.db.flush()
        _dispatch_event(ctx, repo, d, "exception_reported", when, a, stop=stop,
                        details={**skew, "exception_id": str(exc.id), "type": a.exception_type})
        ctx.audit("courier.exception_reported", target_type="dispatch", target_id=d.id, exception_id=str(exc.id))
        return {**outcome, "exception_id": str(exc.id)}

    if a.action == "return_to_depot":
        _require_running(d)
        stops = live_stops(repo, d.id)
        open_stops = [s.sequence for s in stops if s.status not in RESOLVED_STOP]
        if open_stops:
            raise ApiError(409, "stops_unresolved", "Resolve every stop (completed, failed or skipped) first",
                           {"open_stop_sequences": open_stops})
        for shipment in repo.get_many(Shipment, {s.shipment_id for s in stops}, lock=True):
            if shipment.status == ShipmentStatus.DELIVERY_FAILED:
                apply_transition(ctx, repo, shipment, ShipmentStatus.AT_FACILITY, occurred_at=when,
                                 description=f"Returned to depot on dispatch {d.reference}", source="courier",
                                 check_permission=False, dispatch_id=d.id)
        _dispatch_event(ctx, repo, d, "returned_to_depot", when, a, details=skew)
        apply_dispatch_transition(ctx, repo, d, "completed", source="courier")
        d.completed_at = when
        _dispatch_event(ctx, repo, d, "run_completed", when, a)
        ctx.audit("courier.run_completed", target_type="dispatch", target_id=d.id)
        return outcome

    # ---- stop-level actions
    stop = _stop(ctx, repo, d, a.stop_id)  # type: ignore[arg-type]
    shipment = repo.require(Shipment, stop.shipment_id, "shipment", lock=True)
    outcome["stop_id"] = str(stop.id)

    if a.action == "arrive":
        if stop.actual_arrival_at is not None:
            raise ApiError(409, "already_arrived", "Arrival is already recorded for this stop")
        if stop.status in RESOLVED_STOP:  # late-arriving event: back-fill, never rewrite the outcome
            stop.actual_arrival_at = when
            stop.version += 1
            _dispatch_event(ctx, repo, d, "stop_arrived", when, a, stop=stop, details={**skew, "late": True})
            return {**outcome, "late": True}
        _require_running(d)
        stop.status, stop.actual_arrival_at = "arrived", when
        stop.version += 1
        _dispatch_event(ctx, repo, d, "stop_arrived", when, a, stop=stop, details=skew)
        return outcome

    if a.action == "depart":
        if stop.actual_departure_at is not None:
            raise ApiError(409, "already_departed", "Departure is already recorded for this stop")
        if stop.actual_arrival_at is None:
            raise ApiError(409, "not_arrived", "Record arrival before departure")
        stop.actual_departure_at = when
        stop.version += 1
        _dispatch_event(ctx, repo, d, "stop_departed", when, a, stop=stop, details=skew)
        return outcome

    _require_running(d)
    if stop.status not in {"pending", "arrived"}:
        raise ApiError(409, "stop_resolved", f"This stop is already {stop.status}")
    if a.action == "skip_stop":
        if stop.stop_type != "pickup":
            raise ApiError(409, "cannot_skip_delivery", "A delivery stop cannot be skipped; record a failed attempt")
        stop.status, stop.failure_reason = "skipped", a.notes
        stop.actual_departure_at = when
        stop.version += 1
        _dispatch_event(ctx, repo, d, "stop_departed", when, a, stop=stop, details={**skew, "skipped": True,
                                                                                   "notes": a.notes})
        return outcome

    if a.action == "pickup":
        if stop.stop_type != "pickup":
            raise ApiError(409, "wrong_stop_type", "This is not a pickup stop")
        _transition(ctx, repo, shipment, ShipmentStatus.PICKED_UP, when, a, d, stop,
                    f"Collected by courier on {d.reference}", skew)
        _transition(ctx, repo, shipment, ShipmentStatus.OUT_FOR_DELIVERY, when, a, d, stop,
                    f"On board dispatch {d.reference}", {})
        event = "pickup_completed"
    elif a.action == "deliver":
        if stop.stop_type != "delivery":
            raise ApiError(409, "wrong_stop_type", "This is not a delivery stop")
        if shipment.status != ShipmentStatus.OUT_FOR_DELIVERY:
            raise ApiError(409, "not_out_for_delivery", "The shipment must be on board (out for delivery)")
        proof = a.proof
        assert proof is not None
        repo.add(DeliveryProof(shipment_id=shipment.id, dispatch_id=d.id, dispatch_stop_id=stop.id,
                               recipient_name=proof.recipient_name, recipient_relationship=proof.recipient_relationship,
                               confirmed=True,
                               signature_object_id=_proof_object(ctx, repo, proof.signature_object_id, "pod_signature"),
                               photo_object_id=_proof_object(ctx, repo, proof.photo_object_id, "pod_photo"),
                               delivered_at=when, latitude=a.latitude, longitude=a.longitude, notes=proof.notes,
                               recorded_by_user_id=ctx.user_id, recorded_at=now))
        _transition(ctx, repo, shipment, ShipmentStatus.DELIVERED, when, a, d, stop,
                    f"Delivered; received by {proof.recipient_name}", skew)
        event = "delivery_completed"
    else:  # delivery_failed
        if stop.stop_type != "delivery":
            raise ApiError(409, "wrong_stop_type", "This is not a delivery stop")
        if shipment.status != ShipmentStatus.OUT_FOR_DELIVERY:
            raise ApiError(409, "not_out_for_delivery", "The shipment must be on board (out for delivery)")
        attempts = (ctx.db.scalar(select(func.count()).select_from(ShipmentEvent).where(
            ShipmentEvent.organization_id == ctx.org_id, ShipmentEvent.shipment_id == shipment.id,
            ShipmentEvent.status_to == ShipmentStatus.DELIVERY_FAILED)) or 0) + 1
        reason = a.reason_code.replace("_", " ") + (f": {a.notes}" if a.notes else "")  # type: ignore[union-attr]
        _transition(ctx, repo, shipment, ShipmentStatus.DELIVERY_FAILED, when, a, d, stop,
                    f"Delivery attempt {attempts} failed", {**skew, "attempt": attempts,
                                                             "reason_code": a.reason_code}, reason=reason)
        stop.failure_reason = reason
        repo.add(OperationalException(exception_type="delivery_failed" if a.reason_code == "other"
                                      else FAILURE_EXCEPTION[a.reason_code],  # type: ignore[index]
                                      severity="high" if attempts >= MAX_FAILED_ATTEMPTS else "medium",
                                      status="open", shipment_id=shipment.id, dispatch_id=d.id,
                                      dispatch_stop_id=stop.id,
                                      description=f"Attempt {attempts} failed for {shipment.tracking_number}: {reason}",
                                      reported_by_user_id=ctx.user_id, created_at=now))
        outcome["attempt"] = attempts
        if attempts >= MAX_FAILED_ATTEMPTS:
            outcome["max_attempts_reached"] = True
        event = "delivery_failed"
    stop.status = "completed" if a.action in {"pickup", "deliver"} else "failed"
    if stop.actual_arrival_at is None:
        stop.actual_arrival_at = when
    stop.actual_departure_at = when
    stop.version += 1
    _dispatch_event(ctx, repo, d, event, when, a, stop=stop, details={**skew, "reason_code": a.reason_code})
    ctx.audit(f"courier.{a.action}", target_type="shipment", target_id=shipment.id, dispatch=d.reference)
    outcome["shipment_status"] = shipment.status
    return outcome


# Transport-only fields: they legitimately differ between retries of the SAME logical action
# (device_sent_at is stamped per upload attempt; the key travels in a header or the body).
_TRANSPORT_FIELDS = {"device_sent_at", "idempotency_key"}


def action_identity(dispatch_id: Any, action: CourierAction) -> dict[str, Any]:
    """Canonical fingerprint of one courier action, identical for ``/actions`` and ``/sync``.

    A retry with the same key and the same logical action (same stop, action, device
    time, proof, location...) is recognised as a duplicate even if it travels through the
    other endpoint or with a new ``device_sent_at``; a different action under the same key
    is still refused (``idempotency_key_reused``).
    """
    return {"dispatch": str(dispatch_id), "action": action.model_dump(mode="json", exclude=_TRANSPORT_FIELDS)}


def courier_action(ctx: Ctx) -> Result:
    repo = _repo(ctx)
    courier = current_courier(ctx, repo)
    ctx.rate_limit(f"courier-actions:{ctx.user_id}", 600, 3600)
    action = ctx.body(CourierAction)
    key = header_key(ctx) or action.idempotency_key
    dispatch_id = ctx.path_params.get("dispatch_id")

    def effect() -> Result:
        d = _my_dispatch(ctx, repo, courier, lock=True)
        result = _apply(ctx, repo, courier, d, action)
        ctx.db.flush()
        return Result({**result, "dispatch": _run_view(ctx, repo, d)})

    return run_idempotent(ctx, "courier.action", key, action_identity(dispatch_id, action), effect)


def courier_sync(ctx: Ctx) -> dict[str, Any]:
    """Batch upload from an offline device: replayed in real-world (occurred_at) order."""
    repo = _repo(ctx)
    courier = current_courier(ctx, repo)
    ctx.rate_limit(f"courier-actions:{ctx.user_id}", 600, 3600)
    batch = ctx.body(CourierSync)
    now = utcnow()
    order = sorted(range(len(batch.actions)), key=lambda i: (
        effective_time(batch.actions[i].occurred_at, batch.actions[i].device_sent_at, now)[0]
        if batch.actions[i].occurred_at and batch.actions[i].occurred_at < now + MAX_FUTURE
        and batch.actions[i].occurred_at > now - MAX_PAST else now, i))
    results: list[dict[str, Any]] = [{} for _ in batch.actions]
    dispatch_id = ctx.path_params.get("dispatch_id")
    for i in order:
        action = batch.actions[i]
        entry: dict[str, Any] = {"index": i, "idempotency_key": action.idempotency_key, "action": action.action}
        try:
            with ctx.db.begin_nested():
                def effect(a=action) -> Result:
                    d = _my_dispatch(ctx, repo, courier, lock=True)
                    out = _apply(ctx, repo, courier, d, a)
                    ctx.db.flush()
                    return Result(out)
                res = run_idempotent(ctx, "courier.action", action.idempotency_key,
                                     action_identity(dispatch_id, action), effect)
            entry.update({"result": "duplicate" if res.headers.get("Idempotent-Replayed") else "applied",
                          "status": res.status, "outcome": res.data})
        except ApiError as exc:
            entry.update({"result": "rejected", "status": exc.status, "error": {"code": exc.code,
                                                                                   "message": exc.message}})
        results[i] = entry
    d = _my_dispatch(ctx, repo, courier)
    return {"results": results, "applied": sum(1 for r in results if r["result"] == "applied"),
            "duplicates": sum(1 for r in results if r["result"] == "duplicate"),
            "rejected": sum(1 for r in results if r["result"] == "rejected"), "dispatch": _run_view(ctx, repo, d)}


def upload_proof_file(ctx: Ctx) -> Result:
    repo = _repo(ctx)
    current_courier(ctx, repo)
    ctx.rate_limit(f"proof-upload:{ctx.user_id}", 120, 3600)
    req = ctx.body(ProofUpload)
    try:
        data = base64.b64decode(req.data_base64, validate=True)
    except (binascii.Error, ValueError):
        raise ApiError(422, "invalid_file", "data_base64 is not valid base64") from None
    if len(data) > 700_000:
        raise ApiError(413, "file_too_large", "Proof images are limited to 700 KB")
    content_type = sniff_image(data, req.content_type)
    storage = ctx.services.storage
    if storage is None:
        raise ApiError(503, "storage_not_configured", "File storage is not configured")
    object_id = uuid.uuid4()
    key = f"{ctx.org_id}/pod/{object_id}.{'png' if content_type == 'image/png' else 'jpg'}"
    storage.put(key, data, content_type)
    obj = repo.add(StoredObject(id=object_id, purpose=f"pod_{req.purpose}", storage_backend=storage.backend,
                                object_key=key, content_type=content_type, size_bytes=len(data), sha256=digest(data),
                                uploaded_by_user_id=ctx.user_id, created_at=utcnow()))
    ctx.db.flush()
    return Result({"object_id": str(obj.id), "purpose": obj.purpose, "size_bytes": obj.size_bytes,
                   "storage_backend": obj.storage_backend,
                   "development_storage": obj.storage_backend == "local_dev"}, 201)


# ------------------------------------------------------------ staff access
def proof_dict(p: DeliveryProof) -> dict[str, Any]:
    return {"id": str(p.id), "recipient_name": p.recipient_name, "recipient_relationship": p.recipient_relationship,
            "confirmed": p.confirmed, "delivered_at": iso(p.delivered_at), "recorded_at": iso(p.recorded_at),
            "latitude": float(p.latitude) if p.latitude is not None else None,
            "longitude": float(p.longitude) if p.longitude is not None else None, "notes": p.notes,
            "signature_object_id": str(p.signature_object_id) if p.signature_object_id else None,
            "photo_object_id": str(p.photo_object_id) if p.photo_object_id else None}


def get_proof(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    shipment = repo.require(Shipment, ctx.path_uuid("shipment_id"), "shipment")
    proof = ctx.db.scalar(repo.select(DeliveryProof, DeliveryProof.shipment_id == shipment.id))
    if proof is None:
        raise ApiError(404, "proof_not_found", "No proof of delivery has been recorded for this shipment")
    return proof_dict(proof)


def get_proof_file(ctx: Ctx) -> Result:
    repo = _repo(ctx)
    shipment = repo.require(Shipment, ctx.path_uuid("shipment_id"), "shipment")
    proof = ctx.db.scalar(repo.select(DeliveryProof, DeliveryProof.shipment_id == shipment.id))
    object_id = ctx.path_uuid("object_id")
    if proof is None or object_id not in {proof.signature_object_id, proof.photo_object_id}:
        raise ApiError(404, "file_not_found", "File not found")
    obj = repo.require(StoredObject, object_id, "file")
    data = ctx.services.storage.get(obj.object_key)
    return Result(obj.content_type, raw=data, headers={"Cache-Control": "private, no-store",
                                                       "Content-Disposition": "inline"})


def dispatch_timeline(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    d = repo.require(Dispatch, ctx.path_uuid("dispatch_id"), "dispatch")
    rows = ctx.db.scalars(repo.select(DispatchEvent, DispatchEvent.dispatch_id == d.id)
                          .order_by(DispatchEvent.occurred_at, DispatchEvent.recorded_at)).all()
    return {"items": [{"id": str(e.id), "event_type": e.event_type, "occurred_at": iso(e.occurred_at),
                       "recorded_at": iso(e.recorded_at), "stop_id": str(e.dispatch_stop_id) if e.dispatch_stop_id else None,
                       "shipment_id": str(e.shipment_id) if e.shipment_id else None, "source": e.source,
                       "details": e.details} for e in rows]}
