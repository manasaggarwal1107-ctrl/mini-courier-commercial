"""Request schemas for shipments, parcels, tracking, fleet and dispatch.

Units: weights are accepted in kilograms (max 3 decimals) and stored as integer
grams; dimensions in centimetres (max 1 decimal) stored as integer millimetres;
money is integer minor units (e.g. paise) plus an ISO 4217 currency.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal, Optional

from pydantic import Field, field_validator, model_validator

from .identity import Strict, normalise_email, optional_phone

ServiceType = Literal["standard", "express", "same_day", "economy"]
Priority = Literal["low", "normal", "high", "urgent"]
PackageType = Literal["envelope", "box", "pallet", "tube", "bag", "other"]
ShipmentStatusName = Literal["draft", "requested", "created", "awaiting_pickup", "picked_up", "at_facility", "in_transit",
                             "out_for_delivery", "delivered", "delivery_failed", "returned", "cancelled"]
TrackingEventType = Literal["note", "scan", "location_update", "exception", "delivery_attempt", "customer_contact"]
MAX_MINOR = 10**13


def _utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _decimals(value: Decimal, places: int, label: str) -> Decimal:
    if value.as_tuple().exponent < -places:  # type: ignore[operator]
        raise ValueError(f"{label} allows at most {places} decimal place(s)")
    return value


class Coordinates(Strict):
    latitude: Optional[Decimal] = Field(default=None, ge=-90, le=90)
    longitude: Optional[Decimal] = Field(default=None, ge=-180, le=180)

    @model_validator(mode="after")
    def _pair(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Provide both latitude and longitude, or neither")
        for v in (self.latitude, self.longitude):
            if v is not None:
                _decimals(v, 6, "Coordinates")
        return self


class AddressIn(Coordinates):
    contact_name: str = Field(min_length=1, max_length=120)
    company: Optional[str] = Field(default=None, max_length=120)
    phone: Optional[str] = None
    email: Optional[str] = None
    line1: str = Field(min_length=1, max_length=200)
    line2: Optional[str] = Field(default=None, max_length=200)
    city: str = Field(min_length=1, max_length=100)
    region: Optional[str] = Field(default=None, max_length=100)
    postal_code: Optional[str] = Field(default=None, max_length=20)
    country_code: str = Field(min_length=2, max_length=2)

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: Optional[str]) -> Optional[str]:
        return optional_phone(v)

    @field_validator("email")
    @classmethod
    def _email(cls, v: Optional[str]) -> Optional[str]:
        return None if v in (None, "") else normalise_email(v)

    @field_validator("country_code")
    @classmethod
    def _country(cls, v: str) -> str:
        if not v.isalpha():
            raise ValueError("Country code must be two letters (ISO 3166-1 alpha-2)")
        return v.upper()


class ParcelIn(Strict):
    package_type: PackageType = "box"
    description: Optional[str] = Field(default=None, max_length=300)
    weight_kg: Decimal = Field(gt=0, le=2000)
    length_cm: Optional[Decimal] = Field(default=None, gt=0, le=2000)
    width_cm: Optional[Decimal] = Field(default=None, gt=0, le=2000)
    height_cm: Optional[Decimal] = Field(default=None, gt=0, le=2000)
    fragile: bool = False
    handling_instructions: Optional[str] = Field(default=None, max_length=500)
    declared_value_minor: Optional[int] = Field(default=None, ge=0, le=MAX_MINOR)

    @field_validator("weight_kg")
    @classmethod
    def _weight(cls, v: Decimal) -> Decimal:
        return _decimals(v, 3, "Weight")

    @field_validator("length_cm", "width_cm", "height_cm")
    @classmethod
    def _dims(cls, v: Optional[Decimal]) -> Optional[Decimal]:
        return None if v is None else _decimals(v, 1, "Dimensions")

    @model_validator(mode="after")
    def _all_or_no_dims(self):
        dims = [self.length_cm, self.width_cm, self.height_cm]
        if any(d is not None for d in dims) and not all(d is not None for d in dims):
            raise ValueError("Provide length, width and height together, or none of them")
        return self


class ParcelUpdate(ParcelIn):
    weight_kg: Optional[Decimal] = Field(default=None, gt=0, le=2000)  # type: ignore[assignment]
    package_type: Optional[PackageType] = None  # type: ignore[assignment]
    fragile: Optional[bool] = None  # type: ignore[assignment]

    @field_validator("weight_kg")
    @classmethod
    def _weight(cls, v: Optional[Decimal]) -> Optional[Decimal]:  # type: ignore[override]
        return None if v is None else _decimals(v, 3, "Weight")


class _ShipmentFields(Strict):
    reference: Optional[str] = Field(default=None, max_length=64)
    service_type: Optional[ServiceType] = None
    priority: Optional[Priority] = None
    currency: Optional[str] = Field(default=None, min_length=3, max_length=3)
    declared_value_minor: Optional[int] = Field(default=None, ge=0, le=MAX_MINOR)
    delivery_instructions: Optional[str] = Field(default=None, max_length=1000)
    expected_pickup_at: Optional[datetime] = None
    expected_delivery_at: Optional[datetime] = None
    pickup_window_start: Optional[datetime] = None
    pickup_window_end: Optional[datetime] = None
    delivery_window_start: Optional[datetime] = None
    delivery_window_end: Optional[datetime] = None

    @field_validator("currency")
    @classmethod
    def _currency(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if not v.isalpha():
            raise ValueError("Currency must be a 3-letter ISO 4217 code")
        return v.upper()

    @field_validator("expected_pickup_at", "expected_delivery_at", "pickup_window_start", "pickup_window_end",
                     "delivery_window_start", "delivery_window_end")
    @classmethod
    def _tz(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _utc(v)

    @model_validator(mode="after")
    def _window(self):
        if self.expected_pickup_at and self.expected_delivery_at and self.expected_delivery_at < self.expected_pickup_at:
            raise ValueError("Expected delivery cannot be before expected pickup")
        for start, end, label in ((self.pickup_window_start, self.pickup_window_end, "Pickup"),
                                  (self.delivery_window_start, self.delivery_window_end, "Delivery")):
            if start and end and end < start:
                raise ValueError(f"{label} window end cannot be before its start")
        return self


class ShipmentCreate(_ShipmentFields):
    sender: AddressIn
    recipient: AddressIn
    customer_id: Optional[uuid.UUID] = None
    parcels: list[ParcelIn] = Field(default_factory=list, max_length=100)
    submit: bool = False

    @model_validator(mode="after")
    def _submit_needs_parcel(self):
        if self.submit and not self.parcels:
            raise ValueError("Add at least one parcel before submitting the shipment")
        return self


class ShipmentUpdate(_ShipmentFields):
    customer_id: Optional[uuid.UUID] = None
    sender: Optional[AddressIn] = None
    recipient: Optional[AddressIn] = None
    version: int = Field(ge=1)


class ShipmentTransition(Coordinates):
    status: ShipmentStatusName
    occurred_at: Optional[datetime] = None
    location_text: Optional[str] = Field(default=None, max_length=200)
    description: Optional[str] = Field(default=None, max_length=500)
    reason: Optional[str] = Field(default=None, max_length=500)

    @field_validator("occurred_at")
    @classmethod
    def _tz(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _utc(v)


class CancelRequest(Strict):
    reason: str = Field(min_length=1, max_length=500)


class TrackingEventCreate(Coordinates):
    event_type: TrackingEventType
    description: str = Field(min_length=1, max_length=500)
    occurred_at: Optional[datetime] = None
    location_text: Optional[str] = Field(default=None, max_length=200)

    @field_validator("occurred_at")
    @classmethod
    def _tz(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _utc(v)


class BulkShipmentCreate(Strict):
    shipments: list[dict] = Field(min_length=1, max_length=100)


# ---------------------------------------------------------------- fleet
EmploymentType = Literal["employee", "contractor", "partner"]
EmploymentStatus = Literal["active", "inactive", "terminated"]
ManualCourierAvailability = Literal["available", "off_duty", "unavailable"]
VehicleType = Literal["bicycle", "cargo_bike", "motorcycle", "car", "van", "truck", "other"]
VehicleStatus = Literal["active", "maintenance", "retired"]
ManualVehicleAvailability = Literal["available", "unavailable"]
CapacityUnit = Literal["kg", "m3", "parcels"]


class CourierCreate(Strict):
    full_name: str = Field(min_length=1, max_length=120)
    phone: Optional[str] = None
    email: Optional[str] = None
    employment_type: EmploymentType = "employee"
    employment_status: EmploymentStatus = "active"
    availability: ManualCourierAvailability = "off_duty"
    user_id: Optional[uuid.UUID] = None
    notes: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: Optional[str]) -> Optional[str]:
        return optional_phone(v)

    @field_validator("email")
    @classmethod
    def _email(cls, v: Optional[str]) -> Optional[str]:
        return None if v in (None, "") else normalise_email(v)


class CourierUpdate(CourierCreate):
    full_name: Optional[str] = Field(default=None, min_length=1, max_length=120)  # type: ignore[assignment]
    employment_type: Optional[EmploymentType] = None  # type: ignore[assignment]
    employment_status: Optional[EmploymentStatus] = None  # type: ignore[assignment]
    availability: Optional[ManualCourierAvailability] = None  # type: ignore[assignment]
    version: int = Field(ge=1)


class CourierAvailabilityUpdate(Strict):
    availability: ManualCourierAvailability


class VehicleCreate(Strict):
    registration_number: str = Field(min_length=2, max_length=20)
    vehicle_type: VehicleType
    capacity_value: Decimal = Field(gt=0, le=1_000_000)
    capacity_unit: CapacityUnit = "kg"
    make: Optional[str] = Field(default=None, max_length=60)
    model: Optional[str] = Field(default=None, max_length=60)
    status: VehicleStatus = "active"
    maintenance_notes: Optional[str] = Field(default=None, max_length=1000)
    # Optional routing limits.
    average_speed_kmh: Optional[Decimal] = Field(default=None, ge=1, le=150)
    max_route_minutes: Optional[int] = Field(default=None, ge=10, le=1440)
    max_parcel_weight_kg: Optional[Decimal] = Field(default=None, gt=0, le=2000)
    max_parcel_length_cm: Optional[Decimal] = Field(default=None, gt=0, le=2000)
    volume_capacity_m3: Optional[Decimal] = Field(default=None, gt=0, le=10_000)
    parcel_capacity: Optional[int] = Field(default=None, ge=1, le=100_000)

    @field_validator("average_speed_kmh", "max_parcel_length_cm")
    @classmethod
    def _one_place(cls, v: Optional[Decimal]) -> Optional[Decimal]:
        return None if v is None else _decimals(v, 1, "Value")

    @field_validator("max_parcel_weight_kg", "volume_capacity_m3")
    @classmethod
    def _three_places(cls, v: Optional[Decimal]) -> Optional[Decimal]:
        return None if v is None else _decimals(v, 3, "Value")

    @field_validator("registration_number")
    @classmethod
    def _registration(cls, v: str) -> str:
        cleaned = " ".join(v.upper().split())
        if not all(c.isalnum() or c in " -" for c in cleaned):
            raise ValueError("Registration may contain letters, digits, spaces and hyphens only")
        return cleaned

    @field_validator("capacity_value")
    @classmethod
    def _capacity(cls, v: Decimal) -> Decimal:
        return _decimals(v, 3, "Capacity")


class VehicleUpdate(VehicleCreate):
    registration_number: Optional[str] = Field(default=None, min_length=2, max_length=20)  # type: ignore[assignment]
    vehicle_type: Optional[VehicleType] = None  # type: ignore[assignment]
    capacity_value: Optional[Decimal] = Field(default=None, gt=0, le=1_000_000)  # type: ignore[assignment]
    capacity_unit: Optional[CapacityUnit] = None  # type: ignore[assignment]
    status: Optional[VehicleStatus] = None  # type: ignore[assignment]
    version: int = Field(ge=1)

    @field_validator("registration_number")
    @classmethod
    def _registration(cls, v: Optional[str]) -> Optional[str]:  # type: ignore[override]
        return None if v is None else VehicleCreate._registration(v)

    @field_validator("capacity_value")
    @classmethod
    def _capacity(cls, v: Optional[Decimal]) -> Optional[Decimal]:  # type: ignore[override]
        return None if v is None else _decimals(v, 3, "Capacity")


class VehicleAvailabilityUpdate(Strict):
    availability: ManualVehicleAvailability


# ---------------------------------------------------------------- dispatch
DispatchStatusName = Literal["draft", "planned", "assigned", "ready", "in_progress", "completed", "cancelled"]


class DispatchCreate(Strict):
    planned_departure_at: Optional[datetime] = None
    courier_id: Optional[uuid.UUID] = None
    vehicle_id: Optional[uuid.UUID] = None
    notes: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("planned_departure_at")
    @classmethod
    def _tz(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _utc(v)


class DispatchUpdate(DispatchCreate):
    version: int = Field(ge=1)


class DispatchTransition(Strict):
    status: DispatchStatusName
    reason: Optional[str] = Field(default=None, max_length=500)


class AssignShipments(Strict):
    shipment_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)


class RemoveAssignment(Strict):
    reason: Optional[str] = Field(default=None, max_length=300)
