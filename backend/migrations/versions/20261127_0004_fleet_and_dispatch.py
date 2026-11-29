"""Couriers, vehicles, dispatches and shipment-to-dispatch assignments.

Partial unique indexes are the database-level guarantee against double-booking a
courier/vehicle on two active dispatches and against two active assignments of
one shipment, including under concurrent requests.

Revision ID: 20261127_0004
Revises: 20261127_0003
"""
from alembic import op
import sqlalchemy as sa

revision = "20261127_0004"
down_revision = "20261127_0003"
branch_labels = None
depends_on = None

RESERVING = "status IN ('assigned', 'ready', 'in_progress')"


def _timestamps():
    return [sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)]


def _org(table: str):
    return sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT",
                                   name=f"fk_{table}_organization")


def _partial(clause: str) -> dict:
    return {"postgresql_where": sa.text(clause), "sqlite_where": sa.text(clause)}


def upgrade() -> None:
    op.create_table("couriers",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid()), sa.Column("full_name", sa.String(120), nullable=False),
        sa.Column("phone", sa.String(32)), sa.Column("email", sa.String(254)),
        sa.Column("employment_type", sa.String(16), nullable=False),
        sa.Column("employment_status", sa.String(16), nullable=False),
        sa.Column("availability", sa.String(16), nullable=False), sa.Column("notes", sa.String(1000)),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False), *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_couriers"), _org("couriers"),
        sa.UniqueConstraint("organization_id", "id", name="uq_couriers_org_id"),
        sa.CheckConstraint("availability IN ('available', 'assigned', 'on_duty', 'off_duty', 'unavailable')", name="ck_couriers_availability"),
        sa.CheckConstraint("employment_type IN ('employee', 'contractor', 'partner')", name="ck_couriers_employment_type"),
        sa.CheckConstraint("employment_status IN ('active', 'inactive', 'terminated')", name="ck_couriers_employment_status"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL", name="fk_couriers_user"))
    op.create_index("uq_couriers_org_user", "couriers", ["organization_id", "user_id"], unique=True,
                    **_partial("user_id IS NOT NULL"))
    op.create_index("ix_couriers_org_availability", "couriers", ["organization_id", "availability"])

    op.create_table("vehicles",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("registration_number", sa.String(20), nullable=False),
        sa.Column("vehicle_type", sa.String(16), nullable=False),
        sa.Column("capacity_value", sa.Numeric(10, 3), nullable=False),
        sa.Column("capacity_unit", sa.String(8), nullable=False),
        sa.Column("make", sa.String(60)), sa.Column("model", sa.String(60)),
        sa.Column("status", sa.String(16), nullable=False), sa.Column("availability", sa.String(16), nullable=False),
        sa.Column("maintenance_notes", sa.String(1000)),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False), *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_vehicles"), _org("vehicles"),
        sa.UniqueConstraint("organization_id", "id", name="uq_vehicles_org_id"),
        sa.UniqueConstraint("organization_id", "registration_number", name="uq_vehicles_org_registration"),
        sa.CheckConstraint("vehicle_type IN ('bicycle', 'cargo_bike', 'motorcycle', 'car', 'van', 'truck', 'other')", name="ck_vehicles_type"),
        sa.CheckConstraint("status IN ('active', 'maintenance', 'retired')", name="ck_vehicles_status"),
        sa.CheckConstraint("availability IN ('available', 'assigned', 'in_use', 'unavailable')", name="ck_vehicles_availability"),
        sa.CheckConstraint("capacity_unit IN ('kg', 'm3', 'parcels')", name="ck_vehicles_capacity_unit"),
        sa.CheckConstraint("capacity_value > 0", name="ck_vehicles_capacity_positive"),
        sa.CheckConstraint("registration_number = upper(registration_number)", name="ck_vehicles_registration_upper"))
    op.create_index("ix_vehicles_org_availability", "vehicles", ["organization_id", "availability"])

    op.create_table("dispatches",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("reference", sa.String(32), nullable=False), sa.Column("courier_id", sa.Uuid()),
        sa.Column("vehicle_id", sa.Uuid()), sa.Column("status", sa.String(16), nullable=False),
        sa.Column("planned_departure_at", sa.DateTime(timezone=True)),
        sa.Column("actual_departure_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)), sa.Column("cancelled_at", sa.DateTime(timezone=True)),
        sa.Column("notes", sa.String(1000)), sa.Column("created_by_user_id", sa.Uuid()),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False), *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_dispatches"), _org("dispatches"),
        sa.UniqueConstraint("organization_id", "id", name="uq_dispatches_org_id"),
        sa.UniqueConstraint("organization_id", "reference", name="uq_dispatches_org_reference"),
        sa.CheckConstraint("status IN ('draft', 'planned', 'assigned', 'ready', 'in_progress', 'completed', 'cancelled')", name="ck_dispatches_status"),
        sa.CheckConstraint(f"status NOT IN ('assigned', 'ready', 'in_progress') OR "
                           f"(courier_id IS NOT NULL AND vehicle_id IS NOT NULL)", name="ck_dispatches_resources_required"),
        sa.ForeignKeyConstraint(["organization_id", "courier_id"], ["couriers.organization_id", "couriers.id"],
                                ondelete="RESTRICT", name="fk_dispatches_courier"),
        sa.ForeignKeyConstraint(["organization_id", "vehicle_id"], ["vehicles.organization_id", "vehicles.id"],
                                ondelete="RESTRICT", name="fk_dispatches_vehicle"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL", name="fk_dispatches_created_by"))
    op.create_index("uq_dispatches_active_courier", "dispatches", ["courier_id"], unique=True,
                    **_partial(f"courier_id IS NOT NULL AND {RESERVING}"))
    op.create_index("uq_dispatches_active_vehicle", "dispatches", ["vehicle_id"], unique=True,
                    **_partial(f"vehicle_id IS NOT NULL AND {RESERVING}"))
    op.create_index("ix_dispatches_org_status_planned", "dispatches", ["organization_id", "status", "planned_departure_at"])

    op.create_table("dispatch_assignments",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("dispatch_id", sa.Uuid(), nullable=False), sa.Column("shipment_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.Integer()), sa.Column("status", sa.String(16), nullable=False),
        sa.Column("assigned_by_user_id", sa.Uuid()), sa.Column("removed_at", sa.DateTime(timezone=True)),
        sa.Column("removed_by_user_id", sa.Uuid()), sa.Column("removal_reason", sa.String(300)), *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_dispatch_assignments"), _org("dispatch_assignments"),
        sa.CheckConstraint("status IN ('active', 'removed', 'completed')", name="ck_dispatch_assignments_status"),
        sa.CheckConstraint("sequence IS NULL OR sequence > 0", name="ck_dispatch_assignments_sequence"),
        sa.ForeignKeyConstraint(["organization_id", "dispatch_id"], ["dispatches.organization_id", "dispatches.id"],
                                ondelete="RESTRICT", name="fk_dispatch_assignments_dispatch"),
        sa.ForeignKeyConstraint(["organization_id", "shipment_id"], ["shipments.organization_id", "shipments.id"],
                                ondelete="RESTRICT", name="fk_dispatch_assignments_shipment"),
        sa.ForeignKeyConstraint(["assigned_by_user_id"], ["users.id"], ondelete="SET NULL", name="fk_dispatch_assignments_assigned_by"),
        sa.ForeignKeyConstraint(["removed_by_user_id"], ["users.id"], ondelete="SET NULL", name="fk_dispatch_assignments_removed_by"))
    op.create_index("uq_dispatch_assignments_active_shipment", "dispatch_assignments", ["shipment_id"], unique=True,
                    **_partial("status = 'active'"))
    op.create_index("ix_dispatch_assignments_org_dispatch", "dispatch_assignments", ["organization_id", "dispatch_id", "status"])


def downgrade() -> None:
    for table in ("dispatch_assignments", "dispatches", "vehicles", "couriers"):
        op.drop_table(table)
