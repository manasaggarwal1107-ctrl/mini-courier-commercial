"""Shipment, fleet and dispatch persistence models (Phases 04-05).

Every table carries ``organization_id``. Child rows reference parents through
composite ``(organization_id, id)`` foreign keys so the database itself rejects
cross-tenant references even if application code were wrong.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint,
                        Index, Integer, JSON, Numeric, String, Text, UniqueConstraint, Uuid, text)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, TimestampMixin, in_clause as _in, organization_fk

SHIPMENT_STATUSES = ("draft", "requested", "created", "awaiting_pickup", "picked_up", "at_facility", "in_transit",
                     "out_for_delivery", "delivered", "delivery_failed", "returned", "cancelled")
SHIPMENT_ORIGINS = ("staff", "customer_portal", "bulk", "integration")
SERVICE_TYPES = ("standard", "express", "same_day", "economy")
SHIPMENT_PRIORITIES = ("low", "normal", "high", "urgent")
PACKAGE_TYPES = ("envelope", "box", "pallet", "tube", "bag", "other")
EVENT_SOURCES = ("user", "system", "courier", "integration")
COURIER_AVAILABILITY = ("available", "assigned", "on_duty", "off_duty", "unavailable")
EMPLOYMENT_TYPES = ("employee", "contractor", "partner")
EMPLOYMENT_STATUSES = ("active", "inactive", "terminated")
VEHICLE_TYPES = ("bicycle", "cargo_bike", "motorcycle", "car", "van", "truck", "other")
VEHICLE_STATUSES = ("active", "maintenance", "retired")
VEHICLE_AVAILABILITY = ("available", "assigned", "in_use", "unavailable")
CAPACITY_UNITS = ("kg", "m3", "parcels")
DISPATCH_STATUSES = ("draft", "planned", "assigned", "ready", "in_progress", "completed", "cancelled")
DISPATCH_RESERVING_STATUSES = ("assigned", "ready", "in_progress")
ASSIGNMENT_STATUSES = ("active", "removed", "completed")


def _org_fk(columns: list[str], table: str, name: str, ondelete: str = "RESTRICT") -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["organization_id", *columns], [f"{table}.organization_id", f"{table}.id"],
                                ondelete=ondelete, name=name)


def _reserving(column: str) -> Any:
    clause = text(f"{column} IS NOT NULL AND status IN ('assigned', 'ready', 'in_progress')")
    return {"postgresql_where": clause, "sqlite_where": clause}


class Address(TimestampMixin, Base):
    __tablename__ = "addresses"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_addresses_org_id"),
        CheckConstraint("latitude IS NULL OR latitude BETWEEN -90 AND 90", name="ck_addresses_latitude"),
        CheckConstraint("longitude IS NULL OR longitude BETWEEN -180 AND 180", name="ck_addresses_longitude"),
        CheckConstraint("(latitude IS NULL) = (longitude IS NULL)", name="ck_addresses_coordinates_pair"),
        CheckConstraint("length(country_code) = 2", name="ck_addresses_country_code"),
        Index("ix_addresses_org_postal", "organization_id", "postal_code"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    contact_name: Mapped[str] = mapped_column(String(120), nullable=False)
    company: Mapped[str | None] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(32))
    email: Mapped[str | None] = mapped_column(String(254))
    line1: Mapped[str] = mapped_column(String(200), nullable=False)
    line2: Mapped[str | None] = mapped_column(String(200))
    city: Mapped[str] = mapped_column(String(100), nullable=False)
    region: Mapped[str | None] = mapped_column(String(100))
    postal_code: Mapped[str | None] = mapped_column(String(20))
    country_code: Mapped[str] = mapped_column(String(2), nullable=False)
    # Only ever user/integration supplied; the platform never invents geocodes.
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))


class Shipment(TimestampMixin, Base):
    __tablename__ = "shipments"
    __table_args__ = (
        UniqueConstraint("tracking_number", name="uq_shipments_tracking_number"),
        UniqueConstraint("organization_id", "id", name="uq_shipments_org_id"),
        CheckConstraint(_in("status", SHIPMENT_STATUSES), name="ck_shipments_status"),
        CheckConstraint(_in("service_type", SERVICE_TYPES), name="ck_shipments_service_type"),
        CheckConstraint(_in("priority", SHIPMENT_PRIORITIES), name="ck_shipments_priority"),
        CheckConstraint("declared_value_minor IS NULL OR declared_value_minor >= 0", name="ck_shipments_declared_value"),
        CheckConstraint("length(currency) = 3", name="ck_shipments_currency"),
        CheckConstraint("version > 0", name="ck_shipments_version"),
        _org_fk(["sender_address_id"], "addresses", "fk_shipments_sender_address"),
        _org_fk(["recipient_address_id"], "addresses", "fk_shipments_recipient_address"),
        Index("ix_shipments_org_status_created", "organization_id", "status", "created_at"),
        Index("ix_shipments_org_created", "organization_id", "created_at"),
        Index("ix_shipments_org_reference", "organization_id", "reference"),
        Index("ix_shipments_org_expected_delivery", "organization_id", "expected_delivery_at"),
        CheckConstraint(_in("origin", SHIPMENT_ORIGINS), name="ck_shipments_origin"),
        _org_fk(["customer_id"], "customers", "fk_shipments_customer"),
        Index("ix_shipments_org_customer_created", "organization_id", "customer_id", "created_at"),
        CheckConstraint("pickup_window_end IS NULL OR pickup_window_start IS NULL OR "
                        "pickup_window_end >= pickup_window_start", name="ck_shipments_pickup_window"),
        CheckConstraint("delivery_window_end IS NULL OR delivery_window_start IS NULL OR "
                        "delivery_window_end >= delivery_window_start", name="ck_shipments_delivery_window"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    tracking_number: Mapped[str] = mapped_column(String(24), nullable=False)
    reference: Mapped[str | None] = mapped_column(String(64))
    sender_address_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    recipient_address_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    service_type: Mapped[str] = mapped_column(String(16), nullable=False, default="standard")
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="normal")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft")
    declared_value_minor: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR", server_default="INR")
    delivery_instructions: Mapped[str | None] = mapped_column(String(1000))
    expected_pickup_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expected_delivery_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Hard time windows used by route optimisation (start of service must fall inside).
    pickup_window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pickup_window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivery_window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivery_window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    picked_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancellation_reason: Mapped[str | None] = mapped_column(String(500))
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    # Customer ownership and portal workflow (Phase 08).
    customer_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    origin: Mapped[str] = mapped_column(String(16), nullable=False, default="staff", server_default="staff")
    cancellation_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancellation_request_reason: Mapped[str | None] = mapped_column(String(500))
    sender: Mapped[Address] = relationship(primaryjoin="and_(Shipment.sender_address_id == Address.id, "
                                           "Shipment.organization_id == Address.organization_id)",
                                           foreign_keys=[sender_address_id], lazy="joined", viewonly=True)
    recipient: Mapped[Address] = relationship(primaryjoin="and_(Shipment.recipient_address_id == Address.id, "
                                              "Shipment.organization_id == Address.organization_id)",
                                              foreign_keys=[recipient_address_id], lazy="joined", viewonly=True)


class ShipmentParcel(TimestampMixin, Base):
    """A physical package within a shipment. Weight in grams, dimensions in millimetres."""
    __tablename__ = "shipment_parcels"
    __table_args__ = (
        UniqueConstraint("shipment_id", "sequence", name="uq_shipment_parcels_sequence"),
        CheckConstraint(_in("package_type", PACKAGE_TYPES), name="ck_shipment_parcels_package_type"),
        CheckConstraint("weight_g BETWEEN 1 AND 2000000", name="ck_shipment_parcels_weight"),
        CheckConstraint("(length_mm IS NULL OR length_mm BETWEEN 1 AND 20000) AND "
                        "(width_mm IS NULL OR width_mm BETWEEN 1 AND 20000) AND "
                        "(height_mm IS NULL OR height_mm BETWEEN 1 AND 20000)", name="ck_shipment_parcels_dimensions"),
        CheckConstraint("declared_value_minor IS NULL OR declared_value_minor >= 0", name="ck_shipment_parcels_value"),
        CheckConstraint("sequence > 0", name="ck_shipment_parcels_sequence"),
        _org_fk(["shipment_id"], "shipments", "fk_shipment_parcels_shipment", ondelete="CASCADE"),
        Index("ix_shipment_parcels_org_shipment", "organization_id", "shipment_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    shipment_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    package_type: Mapped[str] = mapped_column(String(16), nullable=False, default="box")
    description: Mapped[str | None] = mapped_column(String(300))
    weight_g: Mapped[int] = mapped_column(Integer, nullable=False)
    length_mm: Mapped[int | None] = mapped_column(Integer)
    width_mm: Mapped[int | None] = mapped_column(Integer)
    height_mm: Mapped[int | None] = mapped_column(Integer)
    fragile: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    handling_instructions: Mapped[str | None] = mapped_column(String(500))
    declared_value_minor: Mapped[int | None] = mapped_column(BigInteger)


class ShipmentEvent(Base):
    """Append-only tracking/status history. PostgreSQL additionally blocks UPDATE/DELETE by trigger."""
    __tablename__ = "shipment_events"
    __table_args__ = (
        CheckConstraint(_in("source", EVENT_SOURCES), name="ck_shipment_events_source"),
        CheckConstraint("status_to IS NULL OR " + _in("status_to", SHIPMENT_STATUSES), name="ck_shipment_events_status_to"),
        CheckConstraint("latitude IS NULL OR latitude BETWEEN -90 AND 90", name="ck_shipment_events_latitude"),
        CheckConstraint("longitude IS NULL OR longitude BETWEEN -180 AND 180", name="ck_shipment_events_longitude"),
        _org_fk(["shipment_id"], "shipments", "fk_shipment_events_shipment"),
        _org_fk(["dispatch_id"], "dispatches", "fk_shipment_events_dispatch"),
        _org_fk(["dispatch_stop_id"], "dispatch_stops", "fk_shipment_events_stop"),
        Index("ix_shipment_events_org_shipment_time", "organization_id", "shipment_id", "occurred_at"),
        Index("ix_shipment_events_org_type_time", "organization_id", "event_type", "occurred_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    shipment_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    status_from: Mapped[str | None] = mapped_column(String(24))
    status_to: Mapped[str | None] = mapped_column(String(24))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    location_text: Mapped[str | None] = mapped_column(String(200))
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    description: Mapped[str | None] = mapped_column(String(500))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="user")
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    # Operational context (Phase 07): which run/stop produced the event.
    dispatch_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    dispatch_stop_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))


class Courier(TimestampMixin, Base):
    __tablename__ = "couriers"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_couriers_org_id"),
        CheckConstraint(_in("availability", COURIER_AVAILABILITY), name="ck_couriers_availability"),
        CheckConstraint(_in("employment_type", EMPLOYMENT_TYPES), name="ck_couriers_employment_type"),
        CheckConstraint(_in("employment_status", EMPLOYMENT_STATUSES), name="ck_couriers_employment_status"),
        Index("uq_couriers_org_user", "organization_id", "user_id", unique=True,
              postgresql_where=text("user_id IS NOT NULL"), sqlite_where=text("user_id IS NOT NULL")),
        Index("ix_couriers_org_availability", "organization_id", "availability"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    # Optional link to a login account; a courier record does not require one.
    user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(32))
    email: Mapped[str | None] = mapped_column(String(254))
    employment_type: Mapped[str] = mapped_column(String(16), nullable=False, default="employee")
    employment_status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    availability: Mapped[str] = mapped_column(String(16), nullable=False, default="off_duty")
    notes: Mapped[str | None] = mapped_column(String(1000))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class Vehicle(TimestampMixin, Base):
    __tablename__ = "vehicles"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_vehicles_org_id"),
        UniqueConstraint("organization_id", "registration_number", name="uq_vehicles_org_registration"),
        CheckConstraint(_in("vehicle_type", VEHICLE_TYPES), name="ck_vehicles_type"),
        CheckConstraint(_in("status", VEHICLE_STATUSES), name="ck_vehicles_status"),
        CheckConstraint(_in("availability", VEHICLE_AVAILABILITY), name="ck_vehicles_availability"),
        CheckConstraint(_in("capacity_unit", CAPACITY_UNITS), name="ck_vehicles_capacity_unit"),
        CheckConstraint("capacity_value > 0", name="ck_vehicles_capacity_positive"),
        CheckConstraint("registration_number = upper(registration_number)", name="ck_vehicles_registration_upper"),
        Index("ix_vehicles_org_availability", "organization_id", "availability"),
        CheckConstraint("average_speed_kmh IS NULL OR average_speed_kmh BETWEEN 1 AND 150", name="ck_vehicles_speed"),
        CheckConstraint("max_route_minutes IS NULL OR max_route_minutes BETWEEN 10 AND 1440", name="ck_vehicles_max_route"),
        CheckConstraint("max_parcel_weight_g IS NULL OR max_parcel_weight_g > 0", name="ck_vehicles_max_parcel_weight"),
        CheckConstraint("max_parcel_length_mm IS NULL OR max_parcel_length_mm > 0", name="ck_vehicles_max_parcel_length"),
        CheckConstraint("volume_capacity_m3 IS NULL OR volume_capacity_m3 > 0", name="ck_vehicles_volume_capacity"),
        CheckConstraint("parcel_capacity IS NULL OR parcel_capacity > 0", name="ck_vehicles_parcel_capacity"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    registration_number: Mapped[str] = mapped_column(String(20), nullable=False)
    vehicle_type: Mapped[str] = mapped_column(String(16), nullable=False)
    capacity_value: Mapped[Decimal] = mapped_column(Numeric(10, 3), nullable=False)
    capacity_unit: Mapped[str] = mapped_column(String(8), nullable=False, default="kg")
    make: Mapped[str | None] = mapped_column(String(60))
    model: Mapped[str | None] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    availability: Mapped[str] = mapped_column(String(16), nullable=False, default="available")
    maintenance_notes: Mapped[str | None] = mapped_column(String(1000))
    # Routing limits (all optional). Secondary capacities apply in addition to capacity_value/unit.
    average_speed_kmh: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    max_route_minutes: Mapped[int | None] = mapped_column(Integer)
    max_parcel_weight_g: Mapped[int | None] = mapped_column(Integer)
    max_parcel_length_mm: Mapped[int | None] = mapped_column(Integer)
    volume_capacity_m3: Mapped[Decimal | None] = mapped_column(Numeric(10, 3))
    parcel_capacity: Mapped[int | None] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class Dispatch(TimestampMixin, Base):
    """A delivery run. Later route optimisation attaches ordered stops/metrics to this row."""
    __tablename__ = "dispatches"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_dispatches_org_id"),
        UniqueConstraint("organization_id", "reference", name="uq_dispatches_org_reference"),
        CheckConstraint(_in("status", DISPATCH_STATUSES), name="ck_dispatches_status"),
        CheckConstraint("status NOT IN ('assigned', 'ready', 'in_progress') OR "
                        "(courier_id IS NOT NULL AND vehicle_id IS NOT NULL)", name="ck_dispatches_resources_required"),
        _org_fk(["courier_id"], "couriers", "fk_dispatches_courier"),
        _org_fk(["vehicle_id"], "vehicles", "fk_dispatches_vehicle"),
        # The database is the final guard against double-booking under concurrency.
        Index("uq_dispatches_active_courier", "courier_id", unique=True, **_reserving("courier_id")),
        Index("uq_dispatches_active_vehicle", "vehicle_id", unique=True, **_reserving("vehicle_id")),
        Index("ix_dispatches_org_status_planned", "organization_id", "status", "planned_departure_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    reference: Mapped[str] = mapped_column(String(32), nullable=False)
    courier_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    planned_departure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    actual_departure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(String(1000))
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class DispatchAssignment(TimestampMixin, Base):
    """Shipment-to-dispatch assignment. Rows are never deleted, preserving assignment history."""
    __tablename__ = "dispatch_assignments"
    __table_args__ = (
        CheckConstraint(_in("status", ASSIGNMENT_STATUSES), name="ck_dispatch_assignments_status"),
        CheckConstraint("sequence IS NULL OR sequence > 0", name="ck_dispatch_assignments_sequence"),
        _org_fk(["dispatch_id"], "dispatches", "fk_dispatch_assignments_dispatch"),
        _org_fk(["shipment_id"], "shipments", "fk_dispatch_assignments_shipment"),
        Index("uq_dispatch_assignments_active_shipment", "shipment_id", unique=True,
              postgresql_where=text("status = 'active'"), sqlite_where=text("status = 'active'")),
        Index("ix_dispatch_assignments_org_dispatch", "organization_id", "dispatch_id", "status"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    dispatch_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    shipment_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    sequence: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    assigned_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    removal_reason: Mapped[str | None] = mapped_column(String(300))
