"""Shipment and dispatch state machines plus small domain value helpers.

Pure Python with no database access so the rules are easy to read, review and test.
"""
from __future__ import annotations

import secrets
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import StrEnum


class ShipmentStatus(StrEnum):
    DRAFT = "draft"
    REQUESTED = "requested"          # customer portal request awaiting organization approval
    CREATED = "created"
    AWAITING_PICKUP = "awaiting_pickup"
    PICKED_UP = "picked_up"
    AT_FACILITY = "at_facility"
    IN_TRANSIT = "in_transit"
    OUT_FOR_DELIVERY = "out_for_delivery"
    DELIVERED = "delivered"
    DELIVERY_FAILED = "delivery_failed"
    RETURNED = "returned"
    CANCELLED = "cancelled"


S = ShipmentStatus
SHIPMENT_TRANSITIONS: dict[ShipmentStatus, frozenset[ShipmentStatus]] = {
    S.DRAFT: frozenset({S.CREATED, S.CANCELLED}),
    S.REQUESTED: frozenset({S.CREATED, S.CANCELLED}),
    S.CREATED: frozenset({S.AWAITING_PICKUP, S.PICKED_UP, S.CANCELLED}),
    S.AWAITING_PICKUP: frozenset({S.PICKED_UP, S.CANCELLED}),
    S.PICKED_UP: frozenset({S.AT_FACILITY, S.IN_TRANSIT, S.OUT_FOR_DELIVERY}),
    S.AT_FACILITY: frozenset({S.IN_TRANSIT, S.OUT_FOR_DELIVERY, S.RETURNED}),
    S.IN_TRANSIT: frozenset({S.AT_FACILITY, S.OUT_FOR_DELIVERY, S.RETURNED}),
    S.OUT_FOR_DELIVERY: frozenset({S.DELIVERED, S.DELIVERY_FAILED}),
    S.DELIVERY_FAILED: frozenset({S.OUT_FOR_DELIVERY, S.AT_FACILITY, S.RETURNED}),
    S.DELIVERED: frozenset(),
    S.RETURNED: frozenset(),
    S.CANCELLED: frozenset(),
}
SHIPMENT_TERMINAL = frozenset(s for s, nxt in SHIPMENT_TRANSITIONS.items() if not nxt)
# Details/addresses/parcels may be edited only before the parcel is physically collected.
SHIPMENT_EDITABLE = frozenset({S.DRAFT, S.REQUESTED, S.CREATED, S.AWAITING_PICKUP})
# Statuses a shipment may be in when it is placed on a dispatch run.
SHIPMENT_DISPATCHABLE = frozenset({S.CREATED, S.AWAITING_PICKUP, S.PICKED_UP, S.AT_FACILITY,
                                   S.IN_TRANSIT, S.DELIVERY_FAILED})


def shipment_transition_allowed(current: str, target: str) -> bool:
    try:
        return ShipmentStatus(target) in SHIPMENT_TRANSITIONS[ShipmentStatus(current)]
    except ValueError:
        return False


def shipment_transition_permission(target: str) -> str:
    """Which permission authorises moving a shipment into ``target``."""
    if target == S.CANCELLED:
        return "shipments.cancel"
    if target == S.CREATED:
        return "shipments.update"
    return "shipments.track"


class DispatchStatus(StrEnum):
    DRAFT = "draft"
    PLANNED = "planned"
    ASSIGNED = "assigned"
    READY = "ready"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


D = DispatchStatus
DISPATCH_TRANSITIONS: dict[DispatchStatus, frozenset[DispatchStatus]] = {
    D.DRAFT: frozenset({D.PLANNED, D.CANCELLED}),
    D.PLANNED: frozenset({D.DRAFT, D.ASSIGNED, D.CANCELLED}),
    D.ASSIGNED: frozenset({D.PLANNED, D.READY, D.CANCELLED}),
    D.READY: frozenset({D.ASSIGNED, D.IN_PROGRESS, D.CANCELLED}),
    D.IN_PROGRESS: frozenset({D.COMPLETED}),
    D.COMPLETED: frozenset(),
    D.CANCELLED: frozenset(),
}
DISPATCH_RESERVING = frozenset({D.ASSIGNED, D.READY, D.IN_PROGRESS})
DISPATCH_EDITABLE = frozenset({D.DRAFT, D.PLANNED, D.ASSIGNED, D.READY})


def dispatch_transition_allowed(current: str, target: str) -> bool:
    try:
        return DispatchStatus(target) in DISPATCH_TRANSITIONS[DispatchStatus(current)]
    except ValueError:
        return False


# ----------------------------------------------------------------- identifiers
_TRACKING_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32: no I, L, O, U


def _check_char(body: str) -> str:
    total = sum((i + 1) * _TRACKING_ALPHABET.index(c) for i, c in enumerate(body))
    return _TRACKING_ALPHABET[total % len(_TRACKING_ALPHABET)]


def new_tracking_number() -> str:
    """``MC`` + 11 random base32 characters + 1 check character (~55 bits of entropy).

    Random (not sequential) so numbers cannot be enumerated to discover other
    shipments; uniqueness is enforced by a database constraint with retry.
    """
    body = "".join(secrets.choice(_TRACKING_ALPHABET) for _ in range(11))
    return f"MC{body}{_check_char(body)}"


def tracking_number_valid(value: str) -> bool:
    value = value.strip().upper()
    if len(value) != 14 or not value.startswith("MC"):
        return False
    body, check = value[2:13], value[13]
    return all(c in _TRACKING_ALPHABET for c in body) and _check_char(body) == check


# ------------------------------------------------------------------------ units
def kg_to_grams(value: Decimal | float | int | str) -> int:
    try:
        grams = (Decimal(str(value)) * 1000).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise ValueError("Weight must be a number") from None
    return int(grams)


def cm_to_mm(value: Decimal | float | int | str | None) -> int | None:
    if value is None:
        return None
    try:
        return int((Decimal(str(value)) * 10).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except InvalidOperation:
        raise ValueError("Dimension must be a number") from None


def grams_to_kg(grams: int) -> float:
    return float(Decimal(grams) / 1000)


def mm_to_cm(mm: int | None) -> float | None:
    return None if mm is None else float(Decimal(mm) / 10)


def volume_m3(length_mm: int | None, width_mm: int | None, height_mm: int | None) -> Decimal | None:
    if not (length_mm and width_mm and height_mm):
        return None
    return Decimal(length_mm) * Decimal(width_mm) * Decimal(height_mm) / Decimal(1_000_000_000)
