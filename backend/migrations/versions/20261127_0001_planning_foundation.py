"""Create normalized planning tables.

Revision ID: 20261127_0001
Revises:
"""
from alembic import op
import sqlalchemy as sa

revision = "20261127_0001"
down_revision = None
branch_labels = None
depends_on = None


def _timestamps():
    return [sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)]


def upgrade() -> None:
    op.create_table("locations",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("name", sa.String(60), nullable=False),
        sa.Column("x", sa.Numeric(7, 3), nullable=False), sa.Column("y", sa.Numeric(7, 3), nullable=False),
        *_timestamps(), sa.PrimaryKeyConstraint("id", name="pk_locations"),
        sa.CheckConstraint("x BETWEEN 0 AND 100", name="ck_locations_x_range"),
        sa.CheckConstraint("y BETWEEN 0 AND 100", name="ck_locations_y_range"),
        sa.UniqueConstraint("name", name="uq_locations_name"))

    op.create_table("planner_settings",
        sa.Column("singleton_key", sa.String(16), nullable=False),
        sa.Column("capacity_kg", sa.Integer(), server_default="120", nullable=False),
        sa.Column("depot_name", sa.String(60), server_default="Depot", nullable=False),
        sa.Column("depot_location_id", sa.Uuid(), nullable=True),
        sa.Column("dispatch_time", sa.DateTime(timezone=False), server_default="2026-12-01 09:00:00", nullable=False),
        sa.Column("speed_kmph", sa.Numeric(7, 3), server_default="30", nullable=False),
        sa.Column("service_minutes", sa.Integer(), server_default="5", nullable=False),
        *_timestamps(), sa.CheckConstraint("singleton_key = 'default'", name="ck_planner_settings_singleton"),
        sa.CheckConstraint("capacity_kg BETWEEN 0 AND 100000", name="ck_planner_capacity_range"),
        sa.CheckConstraint("speed_kmph > 0 AND speed_kmph <= 200", name="ck_planner_speed_range"),
        sa.CheckConstraint("service_minutes BETWEEN 0 AND 240", name="ck_planner_service_range"),
        sa.ForeignKeyConstraint(["depot_location_id"], ["locations.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("singleton_key", name="pk_planner_settings"))

    op.create_table("roads",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("location_a_id", sa.Uuid(), nullable=False),
        sa.Column("location_b_id", sa.Uuid(), nullable=False), sa.Column("weight", sa.Numeric(12, 3), nullable=False),
        sa.Column("bidirectional", sa.Boolean(), server_default=sa.true(), nullable=False), *_timestamps(),
        sa.CheckConstraint("location_a_id <> location_b_id", name="ck_roads_distinct_locations"),
        sa.CheckConstraint("weight >= 0", name="ck_roads_nonnegative_weight"),
        sa.ForeignKeyConstraint(["location_a_id"], ["locations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["location_b_id"], ["locations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_roads"),
        sa.UniqueConstraint("location_a_id", "location_b_id", name="uq_roads_directed_pair"))
    op.create_index("ix_roads_location_a", "roads", ["location_a_id"])
    op.create_index("ix_roads_location_b", "roads", ["location_b_id"])

    op.create_table("parcels",
        sa.Column("record_id", sa.Uuid(), nullable=False), sa.Column("parcel_code", sa.String(40), nullable=False),
        sa.Column("destination_name", sa.String(80), nullable=False), sa.Column("destination_location_id", sa.Uuid(), nullable=True),
        sa.Column("weight_kg", sa.Integer(), nullable=False), sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("deadline", sa.DateTime(timezone=False), nullable=False), sa.Column("declared_value", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False), *_timestamps(),
        sa.CheckConstraint("weight_kg BETWEEN 1 AND 10000", name="ck_parcels_weight_range"),
        sa.CheckConstraint("priority BETWEEN 1 AND 5", name="ck_parcels_priority_range"),
        sa.CheckConstraint("declared_value BETWEEN 0 AND 100000000", name="ck_parcels_value_range"),
        sa.CheckConstraint("status IN ('pending', 'delivered', 'cancelled')", name="ck_parcels_status"),
        sa.ForeignKeyConstraint(["destination_location_id"], ["locations.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("record_id", name="pk_parcels"),
        sa.UniqueConstraint("parcel_code", name="uq_parcels_code_workspace"))
    op.create_index("ix_parcels_status_deadline", "parcels", ["status", "deadline"])

    op.create_table("optimization_runs",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("status", sa.String(32), nullable=False),
        sa.Column("capacity_kg", sa.Integer(), nullable=False), sa.Column("depot_name", sa.String(60), nullable=False),
        sa.Column("selected_count", sa.Integer(), nullable=False), sa.Column("used_weight_kg", sa.Integer(), nullable=False),
        sa.Column("total_value", sa.Integer(), nullable=False), sa.Column("total_distance_km", sa.Numeric(14, 3), nullable=False),
        sa.Column("is_current", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("result_data", sa.JSON(), nullable=False), *_timestamps(),
        sa.CheckConstraint("capacity_kg >= 0", name="ck_optimization_capacity_nonnegative"),
        sa.PrimaryKeyConstraint("id", name="pk_optimization_runs"))
    op.create_index("ix_optimization_runs_current", "optimization_runs", ["is_current", "created_at"])

    op.create_table("benchmark_runs",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("is_current", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("result_data", sa.JSON(), nullable=False), *_timestamps(),
        sa.PrimaryKeyConstraint("id", name="pk_benchmark_runs"))
    op.create_index("ix_benchmark_runs_current", "benchmark_runs", ["is_current", "created_at"])

    op.create_table("route_plans",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("optimization_run_id", sa.Uuid(), nullable=False),
        sa.Column("depot_name", sa.String(60), nullable=False), sa.Column("returned_to_depot", sa.Boolean(), nullable=False),
        sa.Column("total_distance_km", sa.Numeric(14, 3), nullable=False), *_timestamps(),
        sa.ForeignKeyConstraint(["optimization_run_id"], ["optimization_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_route_plans"),
        sa.UniqueConstraint("optimization_run_id", name="uq_route_plans_optimization_run"))

    op.create_table("route_stops",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("route_plan_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False), sa.Column("location_id", sa.Uuid(), nullable=True),
        sa.Column("location_name", sa.String(60), nullable=False), sa.Column("leg_distance_km", sa.Numeric(14, 3), nullable=False),
        sa.Column("cumulative_distance_km", sa.Numeric(14, 3), nullable=False), sa.Column("estimated_arrival", sa.String(16), nullable=True),
        *_timestamps(),
        sa.ForeignKeyConstraint(["location_id"], ["locations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["route_plan_id"], ["route_plans.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_route_stops"),
        sa.CheckConstraint("sequence > 0", name="ck_route_stops_sequence_positive"),
        sa.CheckConstraint("leg_distance_km >= 0 AND cumulative_distance_km >= 0", name="ck_route_stops_distance_nonnegative"),
        sa.UniqueConstraint("route_plan_id", "sequence", name="uq_route_stops_sequence"))
    op.create_index("ix_route_stops_location", "route_stops", ["location_id"])

    op.create_table("route_stop_parcels",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("route_stop_id", sa.Uuid(), nullable=False),
        sa.Column("parcel_record_id", sa.Uuid(), nullable=True), sa.Column("parcel_code", sa.String(40), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(["parcel_record_id"], ["parcels.record_id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["route_stop_id"], ["route_stops.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_route_stop_parcels"),
        sa.UniqueConstraint("route_stop_id", "parcel_code", name="uq_route_stop_parcels_code"))
    op.create_index("ix_route_stop_parcels_parcel", "route_stop_parcels", ["parcel_record_id"])


def downgrade() -> None:
    op.drop_index("ix_route_stop_parcels_parcel", table_name="route_stop_parcels")
    op.drop_table("route_stop_parcels")
    op.drop_index("ix_route_stops_location", table_name="route_stops")
    op.drop_table("route_stops")
    op.drop_table("route_plans")
    op.drop_index("ix_benchmark_runs_current", table_name="benchmark_runs")
    op.drop_table("benchmark_runs")
    op.drop_index("ix_optimization_runs_current", table_name="optimization_runs")
    op.drop_table("optimization_runs")
    op.drop_index("ix_parcels_status_deadline", table_name="parcels")
    op.drop_table("parcels")
    op.drop_index("ix_roads_location_b", table_name="roads")
    op.drop_index("ix_roads_location_a", table_name="roads")
    op.drop_table("roads")
    op.drop_table("planner_settings")
    op.drop_table("locations")
