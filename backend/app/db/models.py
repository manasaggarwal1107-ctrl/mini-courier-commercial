"""Normalized planning persistence models (kept separate from Pydantic API models)."""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index,
                        Integer, JSON, Numeric, String, UniqueConstraint, Uuid, func)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, TimestampMixin, organization_fk




class LocationRecord(TimestampMixin, Base):
    __tablename__ = "locations"
    __table_args__ = (UniqueConstraint("organization_id", "name", name="uq_locations_org_name"),
                      UniqueConstraint("organization_id", "id", name="uq_locations_org_id"),
                      CheckConstraint("x BETWEEN 0 AND 100", name="ck_locations_x_range"),
                      CheckConstraint("y BETWEEN 0 AND 100", name="ck_locations_y_range"))
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    x: Mapped[Decimal] = mapped_column(Numeric(7, 3), nullable=False)
    y: Mapped[Decimal] = mapped_column(Numeric(7, 3), nullable=False)


class RoadRecord(TimestampMixin, Base):
    __tablename__ = "roads"
    __table_args__ = (
        UniqueConstraint("location_a_id", "location_b_id", name="uq_roads_directed_pair"),
        CheckConstraint("location_a_id <> location_b_id", name="ck_roads_distinct_locations"),
        CheckConstraint("weight >= 0", name="ck_roads_nonnegative_weight"),
        Index("ix_roads_location_a", "location_a_id"), Index("ix_roads_location_b", "location_b_id"),
        # Composite FKs make a cross-tenant road endpoint impossible at the database level.
        ForeignKeyConstraint(["organization_id", "location_a_id"], ["locations.organization_id", "locations.id"],
                             ondelete="CASCADE", name="fk_roads_org_location_a"),
        ForeignKeyConstraint(["organization_id", "location_b_id"], ["locations.organization_id", "locations.id"],
                             ondelete="CASCADE", name="fk_roads_org_location_b"),
        Index("ix_roads_organization", "organization_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    location_a_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("locations.id", ondelete="CASCADE"), nullable=False)
    location_b_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("locations.id", ondelete="CASCADE"), nullable=False)
    weight: Mapped[Decimal] = mapped_column(Numeric(12, 3), nullable=False)
    bidirectional: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")


class ParcelRecord(TimestampMixin, Base):
    __tablename__ = "parcels"
    __table_args__ = (
        UniqueConstraint("organization_id", "parcel_code", name="uq_parcels_org_code"),
        CheckConstraint("weight_kg BETWEEN 1 AND 10000", name="ck_parcels_weight_range"),
        CheckConstraint("priority BETWEEN 1 AND 5", name="ck_parcels_priority_range"),
        CheckConstraint("declared_value BETWEEN 0 AND 100000000", name="ck_parcels_value_range"),
        CheckConstraint("status IN ('pending', 'delivered', 'cancelled')", name="ck_parcels_status"),
        Index("ix_parcels_status_deadline", "status", "deadline"),
        Index("ix_parcels_org_status_deadline", "organization_id", "status", "deadline"),
    )
    record_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    parcel_code: Mapped[str] = mapped_column(String(40), nullable=False)
    destination_name: Mapped[str] = mapped_column(String(80), nullable=False)
    destination_location_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("locations.id", ondelete="SET NULL"))
    weight_kg: Mapped[int] = mapped_column(Integer, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=False), nullable=False)
    # Integer storage exactly preserves the current whole-currency-unit model;
    # no binary floating point is used for declared value.
    declared_value: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", server_default="pending")
    destination: Mapped[LocationRecord | None] = relationship(foreign_keys=[destination_location_id])


class PlannerSettingsRecord(TimestampMixin, Base):
    __tablename__ = "planner_settings"
    __table_args__ = (
        CheckConstraint("capacity_kg BETWEEN 0 AND 100000", name="ck_planner_capacity_range"),
        CheckConstraint("speed_kmph > 0 AND speed_kmph <= 200", name="ck_planner_speed_range"),
        CheckConstraint("service_minutes BETWEEN 0 AND 240", name="ck_planner_service_range"),
    )
    # One planner configuration per organization (replaces the Phase 02 singleton key).
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), primary_key=True)
    capacity_kg: Mapped[int] = mapped_column(Integer, nullable=False, default=120, server_default="120")
    depot_name: Mapped[str] = mapped_column(String(60), nullable=False, default="Depot", server_default="Depot")
    depot_location_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("locations.id", ondelete="SET NULL"))
    dispatch_time: Mapped[datetime] = mapped_column(DateTime(timezone=False), nullable=False, default=lambda: datetime(2026, 12, 1, 9), server_default="2026-12-01 09:00:00")
    speed_kmph: Mapped[Decimal] = mapped_column(Numeric(7, 3), nullable=False, default=30, server_default="30")
    service_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=5, server_default="5")


class OptimizationRun(TimestampMixin, Base):
    __tablename__ = "optimization_runs"
    __table_args__ = (CheckConstraint("capacity_kg >= 0", name="ck_optimization_capacity_nonnegative"),
                      Index("ix_optimization_runs_current", "is_current", "created_at"),
                      Index("ix_optimization_runs_org_current", "organization_id", "is_current", "created_at"))
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    capacity_kg: Mapped[int] = mapped_column(Integer, nullable=False)
    depot_name: Mapped[str] = mapped_column(String(60), nullable=False)
    selected_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    used_weight_kg: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_value: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_distance_km: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False, default=0)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    result_data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    route_plan: Mapped["RoutePlan | None"] = relationship(back_populates="optimization_run", cascade="all, delete-orphan", uselist=False)


class RoutePlan(TimestampMixin, Base):
    __tablename__ = "route_plans"
    __table_args__ = (UniqueConstraint("optimization_run_id", name="uq_route_plans_optimization_run"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    optimization_run_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("optimization_runs.id", ondelete="CASCADE"), nullable=False)
    depot_name: Mapped[str] = mapped_column(String(60), nullable=False)
    returned_to_depot: Mapped[bool] = mapped_column(Boolean, nullable=False)
    total_distance_km: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    optimization_run: Mapped[OptimizationRun] = relationship(back_populates="route_plan")
    stops: Mapped[list["RouteStop"]] = relationship(back_populates="route_plan", cascade="all, delete-orphan", order_by="RouteStop.sequence")


class RouteStop(TimestampMixin, Base):
    __tablename__ = "route_stops"
    __table_args__ = (UniqueConstraint("route_plan_id", "sequence", name="uq_route_stops_sequence"),
                      CheckConstraint("sequence > 0", name="ck_route_stops_sequence_positive"),
                      CheckConstraint("leg_distance_km >= 0 AND cumulative_distance_km >= 0", name="ck_route_stops_distance_nonnegative"),
                      Index("ix_route_stops_location", "location_id"))
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    route_plan_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("route_plans.id", ondelete="CASCADE"), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    location_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("locations.id", ondelete="SET NULL"))
    location_name: Mapped[str] = mapped_column(String(60), nullable=False)
    leg_distance_km: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    cumulative_distance_km: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    estimated_arrival: Mapped[str | None] = mapped_column(String(16))
    route_plan: Mapped[RoutePlan] = relationship(back_populates="stops")
    deliveries: Mapped[list["RouteStopParcel"]] = relationship(back_populates="route_stop", cascade="all, delete-orphan")


class RouteStopParcel(TimestampMixin, Base):
    """Normalized parcel-to-stop assignment with a durable business-code snapshot."""
    __tablename__ = "route_stop_parcels"
    __table_args__ = (UniqueConstraint("route_stop_id", "parcel_code", name="uq_route_stop_parcels_code"),
                      Index("ix_route_stop_parcels_parcel", "parcel_record_id"))
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    route_stop_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("route_stops.id", ondelete="CASCADE"), nullable=False)
    parcel_record_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("parcels.record_id", ondelete="SET NULL"))
    parcel_code: Mapped[str] = mapped_column(String(40), nullable=False)
    route_stop: Mapped[RouteStop] = relationship(back_populates="deliveries")


class BenchmarkRun(TimestampMixin, Base):
    __tablename__ = "benchmark_runs"
    __table_args__ = (Index("ix_benchmark_runs_current", "is_current", "created_at"),
                      Index("ix_benchmark_runs_org_current", "organization_id", "is_current", "created_at"))
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    result_data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


# Register every mapped table on Base.metadata for Alembic and create_all-based tests.
from . import customers, finance, identity, operations, platform, routing, tracking  # noqa: E402,F401
