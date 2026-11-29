"""Route planning persistence (Phase 06): depots, versioned optimisation runs and dispatch stops.

(Named ``dispatch_route_*`` because the preserved academic planner already owns
``route_plans``/``route_stops`` for its own graph-node parcels; the two models are
intentionally separate and the planner tables are untouched.)

* ``dispatch_route_plans`` is one optimisation run: an immutable record of inputs,
  method, metrics, baseline comparison, warnings and unroutable shipments.
  Only its decision fields (status, decided_*) may change afterwards; a
  PostgreSQL trigger enforces this and blocks deletes.
* ``dispatch_route_plan_routes`` / ``dispatch_route_plan_stops`` are the proposed per-vehicle
  routes and stop sequences of a run (immutable).
* ``dispatch_stops`` are the operational stops created when a plan is accepted;
  couriers record actual times against them. Accepting a newer plan marks the
  previous stops ``superseded`` instead of deleting them.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index,
                        Integer, JSON, Numeric, String, UniqueConstraint, Uuid, text)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, in_clause as _in, organization_fk

PLAN_STATUSES = ("proposed", "accepted", "rejected", "superseded")
PLAN_METHODS = ("auto", "savings", "insertion", "nearest_neighbour")
FEASIBILITY = ("feasible", "partial", "infeasible")
ROUTE_STATUSES = ("proposed", "accepted", "rejected", "superseded")
STOP_TYPES = ("pickup", "delivery")
DISPATCH_STOP_STATUSES = ("pending", "arrived", "completed", "failed", "skipped", "superseded")
DISPATCH_STOP_OPEN = ("pending", "arrived")


def _fk(columns: list[str], table: str, name: str, ondelete: str = "RESTRICT") -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["organization_id", *columns], [f"{table}.organization_id", f"{table}.id"],
                                ondelete=ondelete, name=name)


def _where(clause: str) -> dict[str, Any]:
    return {"postgresql_where": text(clause), "sqlite_where": text(clause)}


class Depot(TimestampMixin, Base):
    __tablename__ = "depots"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_depots_org_id"),
        UniqueConstraint("organization_id", "name", name="uq_depots_org_name"),
        CheckConstraint("latitude BETWEEN -90 AND 90", name="ck_depots_latitude"),
        CheckConstraint("longitude BETWEEN -180 AND 180", name="ck_depots_longitude"),
        CheckConstraint("length(country_code) = 2", name="ck_depots_country_code"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    line1: Mapped[str] = mapped_column(String(200), nullable=False)
    city: Mapped[str] = mapped_column(String(100), nullable=False)
    region: Mapped[str | None] = mapped_column(String(100))
    postal_code: Mapped[str | None] = mapped_column(String(20))
    country_code: Mapped[str] = mapped_column(String(2), nullable=False)
    # A depot must have trusted coordinates: it is the start/end of every route.
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")


class DispatchRoutePlan(Base):
    __tablename__ = "dispatch_route_plans"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_dispatch_route_plans_org_id"),
        UniqueConstraint("organization_id", "plan_number", name="uq_dispatch_route_plans_org_number"),
        CheckConstraint(_in("status", PLAN_STATUSES), name="ck_dispatch_route_plans_status"),
        CheckConstraint(_in("method_requested", PLAN_METHODS), name="ck_dispatch_route_plans_method"),
        CheckConstraint(_in("feasibility", FEASIBILITY), name="ck_dispatch_route_plans_feasibility"),
        CheckConstraint("plan_number > 0", name="ck_dispatch_route_plans_number"),
        _fk(["depot_id"], "depots", "fk_dispatch_route_plans_depot"),
        _fk(["parent_plan_id"], "dispatch_route_plans", "fk_dispatch_route_plans_parent"),
        Index("ix_dispatch_route_plans_org_created", "organization_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    plan_number: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_plan_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    depot_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="proposed")
    method_requested: Mapped[str] = mapped_column(String(24), nullable=False)
    method_used: Mapped[str] = mapped_column(String(48), nullable=False)
    distance_provider: Mapped[str] = mapped_column(String(48), nullable=False)
    feasibility: Mapped[str] = mapped_column(String(16), nullable=False)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    options: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    input_summary: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    baseline_metrics: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    comparison: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    warnings: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    unassigned: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    # Optimistic snapshot: {dispatch_id: version}. Acceptance fails if any dispatch changed since.
    dispatch_versions: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    total_distance_m: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_duration_s: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    assigned_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unassigned_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    execution_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(String(500))


class DispatchRoutePlanRoute(Base):
    __tablename__ = "dispatch_route_plan_routes"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_dispatch_route_plan_routes_org_id"),
        UniqueConstraint("route_plan_id", "dispatch_id", name="uq_dispatch_route_plan_routes_plan_dispatch"),
        CheckConstraint(_in("status", ROUTE_STATUSES), name="ck_dispatch_route_plan_routes_status"),
        _fk(["route_plan_id"], "dispatch_route_plans", "fk_dispatch_route_plan_routes_plan"),
        _fk(["dispatch_id"], "dispatches", "fk_dispatch_route_plan_routes_dispatch"),
        _fk(["vehicle_id"], "vehicles", "fk_dispatch_route_plan_routes_vehicle"),
        _fk(["courier_id"], "couriers", "fk_dispatch_route_plan_routes_courier"),
        # A dispatch has at most one accepted (active) route at any time.
        Index("uq_dispatch_route_plan_routes_accepted_dispatch", "dispatch_id", unique=True, **_where("status = 'accepted'")),
        Index("ix_dispatch_route_plan_routes_org_dispatch", "organization_id", "dispatch_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    route_plan_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    dispatch_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    vehicle_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    courier_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="proposed")
    route_index: Mapped[int] = mapped_column(Integer, nullable=False)
    stop_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    shipment_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    distance_m: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    duration_s: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class DispatchRoutePlanStop(Base):
    __tablename__ = "dispatch_route_plan_stops"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_dispatch_route_plan_stops_org_id"),
        UniqueConstraint("route_plan_route_id", "sequence", name="uq_dispatch_route_plan_stops_sequence"),
        CheckConstraint(_in("stop_type", STOP_TYPES), name="ck_dispatch_route_plan_stops_type"),
        CheckConstraint("sequence > 0", name="ck_dispatch_route_plan_stops_sequence"),
        _fk(["route_plan_route_id"], "dispatch_route_plan_routes", "fk_dispatch_route_plan_stops_route"),
        _fk(["shipment_id"], "shipments", "fk_dispatch_route_plan_stops_shipment"),
        Index("ix_dispatch_route_plan_stops_org_route", "organization_id", "route_plan_route_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    route_plan_route_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    stop_type: Mapped[str] = mapped_column(String(16), nullable=False)
    shipment_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    city: Mapped[str | None] = mapped_column(String(100))
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    planned_arrival_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    planned_departure_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    wait_s: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    service_s: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    distance_from_prev_m: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    travel_s: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    window_start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    window_end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    load_after: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class DispatchStop(TimestampMixin, Base):
    __tablename__ = "dispatch_stops"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_dispatch_stops_org_id"),
        CheckConstraint(_in("stop_type", STOP_TYPES), name="ck_dispatch_stops_type"),
        CheckConstraint(_in("status", DISPATCH_STOP_STATUSES), name="ck_dispatch_stops_status"),
        CheckConstraint("sequence > 0", name="ck_dispatch_stops_sequence"),
        CheckConstraint("version > 0", name="ck_dispatch_stops_version"),
        _fk(["dispatch_id"], "dispatches", "fk_dispatch_stops_dispatch"),
        _fk(["route_plan_id"], "dispatch_route_plans", "fk_dispatch_stops_plan"),
        _fk(["route_plan_stop_id"], "dispatch_route_plan_stops", "fk_dispatch_stops_plan_stop"),
        _fk(["shipment_id"], "shipments", "fk_dispatch_stops_shipment"),
        # One live stop per sequence slot and one open stop of each type per shipment.
        Index("uq_dispatch_stops_live_sequence", "dispatch_id", "sequence", unique=True,
              **_where("status <> 'superseded'")),
        Index("uq_dispatch_stops_open_shipment", "shipment_id", "stop_type", unique=True,
              **_where("status IN ('pending', 'arrived')")),
        Index("ix_dispatch_stops_org_dispatch", "organization_id", "dispatch_id", "status"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    dispatch_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    route_plan_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    route_plan_stop_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    shipment_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    stop_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    planned_arrival_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    planned_departure_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actual_arrival_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    actual_departure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    distance_from_prev_m: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    travel_s: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    service_s: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failure_reason: Mapped[str | None] = mapped_column(String(300))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
