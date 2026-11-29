"""Public, unauthenticated shipment tracking by tracking number (Phase 07).

Privacy rules (enforced by construction, tested in test_delivery_operations.py):
the response contains ONLY the carrier's display name, service type, status,
city-level origin/destination, an expected delivery DATE and status-change
events with a public label and (where derivable) a city. It never contains names,
emails, phones, street addresses, delivery instructions, internal notes,
courier/vehicle details, coordinates or financial values.

Abuse protection: tracking numbers are random (~55 bits) with a check character;
malformed and unknown numbers return the same 404; requests are rate limited per
client IP and per tracking number; responses are ``no-store`` and ``noindex``.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select

from ..api.framework import Ctx, Result, iso
from ..db.identity import Organization
from ..db.operations import Shipment, ShipmentEvent
from ..db.tenancy import bind_tenant, tracking_organization
from ..domain.lifecycle import tracking_number_valid
from ..errors import ApiError

PUBLIC_LABELS = {
    "requested": "Shipment requested", "created": "Shipment information received",
    "awaiting_pickup": "Awaiting pickup", "picked_up": "Picked up", "at_facility": "At a facility",
    "in_transit": "In transit", "out_for_delivery": "Out for delivery", "delivered": "Delivered",
    "delivery_failed": "Delivery attempted", "returned": "Returned to sender", "cancelled": "Cancelled",
}
NOT_FOUND = ApiError(404, "tracking_not_found", "No shipment matches this tracking number")
HEADERS = {"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"}


def _city(status: str, shipment: Shipment) -> str | None:
    if status in {"picked_up", "awaiting_pickup"}:
        return shipment.sender.city
    if status in {"out_for_delivery", "delivered", "delivery_failed"}:
        return shipment.recipient.city
    return None


def public_view(ctx: Ctx, shipment: Shipment, org_name: str) -> dict[str, Any]:
    events = ctx.db.scalars(select(ShipmentEvent).where(
        ShipmentEvent.organization_id == shipment.organization_id, ShipmentEvent.shipment_id == shipment.id,
        ShipmentEvent.status_to.is_not(None)).order_by(ShipmentEvent.occurred_at, ShipmentEvent.recorded_at)).all()
    return {
        "tracking_number": shipment.tracking_number, "carrier": org_name, "status": shipment.status,
        "status_label": PUBLIC_LABELS.get(shipment.status, shipment.status), "service_type": shipment.service_type,
        "origin": {"city": shipment.sender.city, "country_code": shipment.sender.country_code},
        "destination": {"city": shipment.recipient.city, "country_code": shipment.recipient.country_code},
        "expected_delivery_date": shipment.expected_delivery_at.date().isoformat() if shipment.expected_delivery_at else None,
        "delivered_at": iso(shipment.delivered_at),
        "events": [{"status": e.status_to, "label": PUBLIC_LABELS.get(e.status_to or "", e.status_to),
                    "occurred_at": iso(e.occurred_at), "city": _city(e.status_to or "", shipment)} for e in events],
    }


def track(ctx: Ctx) -> Result:
    ctx.rate_limit(f"public-tracking:ip:{ctx.ip}", 30, 60)
    number = str(ctx.path_params.get("tracking_number", "")).strip().upper()
    if not tracking_number_valid(number):
        raise NOT_FOUND
    ctx.rate_limit(f"public-tracking:number:{number}", 120, 3600)
    org_id = tracking_organization(ctx.db, number)   # narrow SECURITY DEFINER lookup (id only)
    if org_id is None:
        raise NOT_FOUND
    bind_tenant(ctx.db, org_id)
    shipment = ctx.db.scalar(select(Shipment).where(Shipment.organization_id == org_id,
                                                    Shipment.tracking_number == number))
    if shipment is None or shipment.status == "draft":
        raise NOT_FOUND
    org = ctx.db.get(Organization, shipment.organization_id)
    if org is None or org.status != "active":
        raise NOT_FOUND
    return Result(public_view(ctx, shipment, org.name), headers=HEADERS)
