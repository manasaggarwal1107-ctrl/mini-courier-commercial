"""Delivery operations persistence (Phase 07) and shared platform infrastructure.

* ``dispatch_events``   append-only run/stop timeline (run started, stop arrived, ...).
* ``delivery_proofs``   immutable proof-of-delivery records; binaries live in object
                        storage and are referenced through ``stored_objects``.
* ``stored_objects``    immutable metadata for uploaded files (never the bytes).
* ``operational_exceptions`` open/resolved operational problems (failed attempts, ...).
* ``idempotency_records`` replay protection for retried mutating requests.
* ``rate_limit_buckets``  fixed-window counters shared by every app instance.

Timestamps: ``occurred_at`` is when the event happened according to the device
(after documented clock-skew correction); ``recorded_at`` is the server receipt
time and is authoritative for ordering ties and auditing.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index,
                        Integer, JSON, Numeric, String, UniqueConstraint, Uuid)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, in_clause as _in, organization_fk

DISPATCH_EVENT_TYPES = ("run_started", "stop_arrived", "stop_departed", "pickup_completed", "delivery_completed",
                        "delivery_failed", "exception_reported", "returned_to_depot", "run_completed")
EVENT_SOURCES = ("courier", "user", "system", "integration")
OBJECT_PURPOSES = ("pod_signature", "pod_photo")
EXCEPTION_TYPES = ("delivery_failed", "recipient_unavailable", "address_issue", "damaged", "vehicle_issue",
                   "delay", "refused", "other")
EXCEPTION_SEVERITIES = ("low", "medium", "high")
EXCEPTION_STATUSES = ("open", "resolved")


def _fk(columns: list[str], table: str, name: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["organization_id", *columns], [f"{table}.organization_id", f"{table}.id"],
                                ondelete="RESTRICT", name=name)


class DispatchEvent(Base):
    __tablename__ = "dispatch_events"
    __table_args__ = (
        CheckConstraint(_in("event_type", DISPATCH_EVENT_TYPES), name="ck_dispatch_events_type"),
        CheckConstraint(_in("source", EVENT_SOURCES), name="ck_dispatch_events_source"),
        CheckConstraint("latitude IS NULL OR latitude BETWEEN -90 AND 90", name="ck_dispatch_events_latitude"),
        CheckConstraint("longitude IS NULL OR longitude BETWEEN -180 AND 180", name="ck_dispatch_events_longitude"),
        _fk(["dispatch_id"], "dispatches", "fk_dispatch_events_dispatch"),
        _fk(["dispatch_stop_id"], "dispatch_stops", "fk_dispatch_events_stop"),
        _fk(["shipment_id"], "shipments", "fk_dispatch_events_shipment"),
        Index("ix_dispatch_events_org_dispatch_time", "organization_id", "dispatch_id", "occurred_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    dispatch_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    dispatch_stop_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    shipment_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class StoredObject(Base):
    __tablename__ = "stored_objects"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_stored_objects_org_id"),
        UniqueConstraint("storage_backend", "object_key", name="uq_stored_objects_key"),
        CheckConstraint(_in("purpose", OBJECT_PURPOSES), name="ck_stored_objects_purpose"),
        CheckConstraint("content_type IN ('image/png', 'image/jpeg')", name="ck_stored_objects_content_type"),
        CheckConstraint("size_bytes > 0", name="ck_stored_objects_size"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    purpose: Mapped[str] = mapped_column(String(24), nullable=False)
    storage_backend: Mapped[str] = mapped_column(String(24), nullable=False)
    object_key: Mapped[str] = mapped_column(String(200), nullable=False)
    content_type: Mapped[str] = mapped_column(String(40), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    uploaded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DeliveryProof(Base):
    __tablename__ = "delivery_proofs"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_delivery_proofs_org_id"),
        UniqueConstraint("shipment_id", name="uq_delivery_proofs_shipment"),
        CheckConstraint("latitude IS NULL OR latitude BETWEEN -90 AND 90", name="ck_delivery_proofs_latitude"),
        CheckConstraint("longitude IS NULL OR longitude BETWEEN -180 AND 180", name="ck_delivery_proofs_longitude"),
        _fk(["shipment_id"], "shipments", "fk_delivery_proofs_shipment"),
        _fk(["dispatch_id"], "dispatches", "fk_delivery_proofs_dispatch"),
        _fk(["dispatch_stop_id"], "dispatch_stops", "fk_delivery_proofs_stop"),
        _fk(["signature_object_id"], "stored_objects", "fk_delivery_proofs_signature"),
        _fk(["photo_object_id"], "stored_objects", "fk_delivery_proofs_photo"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    shipment_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    dispatch_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    dispatch_stop_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    recipient_name: Mapped[str] = mapped_column(String(120), nullable=False)
    recipient_relationship: Mapped[str | None] = mapped_column(String(60))
    confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    signature_object_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    photo_object_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    delivered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    notes: Mapped[str | None] = mapped_column(String(500))
    recorded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OperationalException(Base):
    __tablename__ = "operational_exceptions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_operational_exceptions_org_id"),
        CheckConstraint(_in("exception_type", EXCEPTION_TYPES), name="ck_operational_exceptions_type"),
        CheckConstraint(_in("severity", EXCEPTION_SEVERITIES), name="ck_operational_exceptions_severity"),
        CheckConstraint(_in("status", EXCEPTION_STATUSES), name="ck_operational_exceptions_status"),
        _fk(["shipment_id"], "shipments", "fk_operational_exceptions_shipment"),
        _fk(["dispatch_id"], "dispatches", "fk_operational_exceptions_dispatch"),
        _fk(["dispatch_stop_id"], "dispatch_stops", "fk_operational_exceptions_stop"),
        Index("ix_operational_exceptions_org_status", "organization_id", "status", "created_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    exception_type: Mapped[str] = mapped_column(String(24), nullable=False)
    severity: Mapped[str] = mapped_column(String(8), nullable=False, default="medium")
    status: Mapped[str] = mapped_column(String(8), nullable=False, default="open")
    shipment_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    dispatch_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    dispatch_stop_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    reported_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    resolution_note: Mapped[str | None] = mapped_column(String(500))


class IdempotencyRecord(Base):
    """One stored response per (user, scope, key). Written in the same transaction as the effect."""
    __tablename__ = "idempotency_records"
    __table_args__ = (
        UniqueConstraint("user_id", "scope", "idempotency_key", name="uq_idempotency_records_key"),
        Index("ix_idempotency_records_created", "created_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"))
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    scope: Mapped[str] = mapped_column(String(80), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(100), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[Any] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RateLimitBucket(Base):
    """Fixed-window counter keyed by SHA-256 of the limiter key (keys may contain emails/IPs)."""
    __tablename__ = "rate_limit_buckets"
    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_start: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    hits: Mapped[int] = mapped_column(Integer, nullable=False)
    expires_at: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
