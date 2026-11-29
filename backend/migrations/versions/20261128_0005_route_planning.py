"""Route planning (Phase 06): depots, versioned dispatch route plans, dispatch stops,
shipment time windows and vehicle routing limits.

Data safety: additive only. New nullable columns on ``shipments``/``vehicles`` need
no backfill. Downgrade drops only the new tables/columns (route plan history would
be lost, so it is intended for development rollback only).

PostgreSQL immutability guards (``courier_guard_immutable``):
* ``dispatch_route_plans``: only status/decision columns may change; no deletes.
* ``dispatch_route_plan_routes``: only status may change; no deletes.
* ``dispatch_route_plan_stops``: append-only.

Revision ID: 20261128_0005
Revises: 20261127_0004
Create Date: 2026-11-28
"""
from alembic import op
import sqlalchemy as sa


revision = '20261128_0005'
down_revision = '20261127_0004'
branch_labels = None
depends_on = None

GUARD_FUNCTION = """
CREATE OR REPLACE FUNCTION courier_guard_immutable() RETURNS trigger AS $$
BEGIN
    -- TG_ARGV lists the only columns an UPDATE may change. Deletes are never allowed.
    IF TG_OP = 'UPDATE' AND (to_jsonb(NEW) - TG_ARGV) = (to_jsonb(OLD) - TG_ARGV) THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION '% rows are immutable (allowed changes: %)', TG_TABLE_NAME, TG_ARGV
        USING ERRCODE = 'integrity_constraint_violation';
END
$$ LANGUAGE plpgsql
"""
GUARDS = {
    "dispatch_route_plans": ["status", "decided_by_user_id", "decided_at", "decision_note", "created_by_user_id"],
    "dispatch_route_plan_routes": ["status"],
    "dispatch_route_plan_stops": [],
}
SHIPMENT_CHECKS = {
    "ck_shipments_pickup_window": "pickup_window_end IS NULL OR pickup_window_start IS NULL OR pickup_window_end >= pickup_window_start",
    "ck_shipments_delivery_window": "delivery_window_end IS NULL OR delivery_window_start IS NULL OR delivery_window_end >= delivery_window_start",
}
VEHICLE_CHECKS = {
    "ck_vehicles_speed": "average_speed_kmh IS NULL OR average_speed_kmh BETWEEN 1 AND 150",
    "ck_vehicles_max_route": "max_route_minutes IS NULL OR max_route_minutes BETWEEN 10 AND 1440",
    "ck_vehicles_max_parcel_weight": "max_parcel_weight_g IS NULL OR max_parcel_weight_g > 0",
    "ck_vehicles_max_parcel_length": "max_parcel_length_mm IS NULL OR max_parcel_length_mm > 0",
    "ck_vehicles_volume_capacity": "volume_capacity_m3 IS NULL OR volume_capacity_m3 > 0",
    "ck_vehicles_parcel_capacity": "parcel_capacity IS NULL OR parcel_capacity > 0",
}


def upgrade() -> None:
    op.create_table('depots',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('line1', sa.String(length=200), nullable=False),
    sa.Column('city', sa.String(length=100), nullable=False),
    sa.Column('region', sa.String(length=100), nullable=True),
    sa.Column('postal_code', sa.String(length=20), nullable=True),
    sa.Column('country_code', sa.String(length=2), nullable=False),
    sa.Column('latitude', sa.Numeric(precision=9, scale=6), nullable=False),
    sa.Column('longitude', sa.Numeric(precision=9, scale=6), nullable=False),
    sa.Column('active', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint('latitude BETWEEN -90 AND 90', name='ck_depots_latitude'),
    sa.CheckConstraint('length(country_code) = 2', name='ck_depots_country_code'),
    sa.CheckConstraint('longitude BETWEEN -180 AND 180', name='ck_depots_longitude'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_depots_org_id'),
    sa.UniqueConstraint('organization_id', 'name', name='uq_depots_org_name')
    )
    op.create_table('dispatch_route_plans',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('plan_number', sa.Integer(), nullable=False),
    sa.Column('parent_plan_id', sa.Uuid(), nullable=True),
    sa.Column('depot_id', sa.Uuid(), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('method_requested', sa.String(length=24), nullable=False),
    sa.Column('method_used', sa.String(length=48), nullable=False),
    sa.Column('distance_provider', sa.String(length=48), nullable=False),
    sa.Column('feasibility', sa.String(length=16), nullable=False),
    sa.Column('start_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('options', sa.JSON(), nullable=False),
    sa.Column('input_summary', sa.JSON(), nullable=False),
    sa.Column('metrics', sa.JSON(), nullable=False),
    sa.Column('baseline_metrics', sa.JSON(), nullable=True),
    sa.Column('comparison', sa.JSON(), nullable=True),
    sa.Column('warnings', sa.JSON(), nullable=False),
    sa.Column('unassigned', sa.JSON(), nullable=False),
    sa.Column('dispatch_versions', sa.JSON(), nullable=False),
    sa.Column('total_distance_m', sa.BigInteger(), nullable=False),
    sa.Column('total_duration_s', sa.BigInteger(), nullable=False),
    sa.Column('assigned_count', sa.Integer(), nullable=False),
    sa.Column('unassigned_count', sa.Integer(), nullable=False),
    sa.Column('execution_ms', sa.Integer(), nullable=False),
    sa.Column('created_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('decided_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('decision_note', sa.String(length=500), nullable=True),
    sa.CheckConstraint("feasibility IN ('feasible', 'partial', 'infeasible')", name='ck_dispatch_route_plans_feasibility'),
    sa.CheckConstraint("method_requested IN ('auto', 'savings', 'insertion', 'nearest_neighbour')", name='ck_dispatch_route_plans_method'),
    sa.CheckConstraint("status IN ('proposed', 'accepted', 'rejected', 'superseded')", name='ck_dispatch_route_plans_status'),
    sa.CheckConstraint('plan_number > 0', name='ck_dispatch_route_plans_number'),
    sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['decided_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['organization_id', 'depot_id'], ['depots.organization_id', 'depots.id'], name='fk_dispatch_route_plans_depot', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'parent_plan_id'], ['dispatch_route_plans.organization_id', 'dispatch_route_plans.id'], name='fk_dispatch_route_plans_parent', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_dispatch_route_plans_org_id'),
    sa.UniqueConstraint('organization_id', 'plan_number', name='uq_dispatch_route_plans_org_number')
    )
    op.create_index('ix_dispatch_route_plans_org_created', 'dispatch_route_plans', ['organization_id', 'created_at'], unique=False)
    op.create_table('dispatch_route_plan_routes',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('route_plan_id', sa.Uuid(), nullable=False),
    sa.Column('dispatch_id', sa.Uuid(), nullable=False),
    sa.Column('vehicle_id', sa.Uuid(), nullable=False),
    sa.Column('courier_id', sa.Uuid(), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('route_index', sa.Integer(), nullable=False),
    sa.Column('stop_count', sa.Integer(), nullable=False),
    sa.Column('shipment_count', sa.Integer(), nullable=False),
    sa.Column('distance_m', sa.BigInteger(), nullable=False),
    sa.Column('duration_s', sa.BigInteger(), nullable=False),
    sa.Column('start_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('end_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('metrics', sa.JSON(), nullable=False),
    sa.CheckConstraint("status IN ('proposed', 'accepted', 'rejected', 'superseded')", name='ck_dispatch_route_plan_routes_status'),
    sa.ForeignKeyConstraint(['organization_id', 'courier_id'], ['couriers.organization_id', 'couriers.id'], name='fk_dispatch_route_plan_routes_courier', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'dispatch_id'], ['dispatches.organization_id', 'dispatches.id'], name='fk_dispatch_route_plan_routes_dispatch', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'route_plan_id'], ['dispatch_route_plans.organization_id', 'dispatch_route_plans.id'], name='fk_dispatch_route_plan_routes_plan', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'vehicle_id'], ['vehicles.organization_id', 'vehicles.id'], name='fk_dispatch_route_plan_routes_vehicle', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_dispatch_route_plan_routes_org_id'),
    sa.UniqueConstraint('route_plan_id', 'dispatch_id', name='uq_dispatch_route_plan_routes_plan_dispatch')
    )
    op.create_index('ix_dispatch_route_plan_routes_org_dispatch', 'dispatch_route_plan_routes', ['organization_id', 'dispatch_id'], unique=False)
    op.create_index('uq_dispatch_route_plan_routes_accepted_dispatch', 'dispatch_route_plan_routes', ['dispatch_id'], unique=True, postgresql_where=sa.text("status = 'accepted'"), sqlite_where=sa.text("status = 'accepted'"))
    op.create_table('dispatch_route_plan_stops',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('route_plan_route_id', sa.Uuid(), nullable=False),
    sa.Column('sequence', sa.Integer(), nullable=False),
    sa.Column('stop_type', sa.String(length=16), nullable=False),
    sa.Column('shipment_id', sa.Uuid(), nullable=False),
    sa.Column('city', sa.String(length=100), nullable=True),
    sa.Column('latitude', sa.Numeric(precision=9, scale=6), nullable=False),
    sa.Column('longitude', sa.Numeric(precision=9, scale=6), nullable=False),
    sa.Column('planned_arrival_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('planned_departure_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('wait_s', sa.Integer(), nullable=False),
    sa.Column('service_s', sa.Integer(), nullable=False),
    sa.Column('distance_from_prev_m', sa.Integer(), nullable=False),
    sa.Column('travel_s', sa.Integer(), nullable=False),
    sa.Column('window_start_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('window_end_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('load_after', sa.JSON(), nullable=False),
    sa.CheckConstraint("stop_type IN ('pickup', 'delivery')", name='ck_dispatch_route_plan_stops_type'),
    sa.CheckConstraint('sequence > 0', name='ck_dispatch_route_plan_stops_sequence'),
    sa.ForeignKeyConstraint(['organization_id', 'route_plan_route_id'], ['dispatch_route_plan_routes.organization_id', 'dispatch_route_plan_routes.id'], name='fk_dispatch_route_plan_stops_route', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'shipment_id'], ['shipments.organization_id', 'shipments.id'], name='fk_dispatch_route_plan_stops_shipment', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_dispatch_route_plan_stops_org_id'),
    sa.UniqueConstraint('route_plan_route_id', 'sequence', name='uq_dispatch_route_plan_stops_sequence')
    )
    op.create_index('ix_dispatch_route_plan_stops_org_route', 'dispatch_route_plan_stops', ['organization_id', 'route_plan_route_id'], unique=False)
    op.create_table('dispatch_stops',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('dispatch_id', sa.Uuid(), nullable=False),
    sa.Column('route_plan_id', sa.Uuid(), nullable=False),
    sa.Column('route_plan_stop_id', sa.Uuid(), nullable=False),
    sa.Column('shipment_id', sa.Uuid(), nullable=False),
    sa.Column('sequence', sa.Integer(), nullable=False),
    sa.Column('stop_type', sa.String(length=16), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('planned_arrival_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('planned_departure_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('actual_arrival_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('actual_departure_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('distance_from_prev_m', sa.Integer(), nullable=False),
    sa.Column('travel_s', sa.Integer(), nullable=False),
    sa.Column('service_s', sa.Integer(), nullable=False),
    sa.Column('failure_reason', sa.String(length=300), nullable=True),
    sa.Column('version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("status IN ('pending', 'arrived', 'completed', 'failed', 'skipped', 'superseded')", name='ck_dispatch_stops_status'),
    sa.CheckConstraint("stop_type IN ('pickup', 'delivery')", name='ck_dispatch_stops_type'),
    sa.CheckConstraint('sequence > 0', name='ck_dispatch_stops_sequence'),
    sa.CheckConstraint('version > 0', name='ck_dispatch_stops_version'),
    sa.ForeignKeyConstraint(['organization_id', 'dispatch_id'], ['dispatches.organization_id', 'dispatches.id'], name='fk_dispatch_stops_dispatch', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'route_plan_id'], ['dispatch_route_plans.organization_id', 'dispatch_route_plans.id'], name='fk_dispatch_stops_plan', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'route_plan_stop_id'], ['dispatch_route_plan_stops.organization_id', 'dispatch_route_plan_stops.id'], name='fk_dispatch_stops_plan_stop', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'shipment_id'], ['shipments.organization_id', 'shipments.id'], name='fk_dispatch_stops_shipment', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_dispatch_stops_org_id')
    )
    op.create_index('ix_dispatch_stops_org_dispatch', 'dispatch_stops', ['organization_id', 'dispatch_id', 'status'], unique=False)
    op.create_index('uq_dispatch_stops_live_sequence', 'dispatch_stops', ['dispatch_id', 'sequence'], unique=True, postgresql_where=sa.text("status <> 'superseded'"), sqlite_where=sa.text("status <> 'superseded'"))
    op.create_index('uq_dispatch_stops_open_shipment', 'dispatch_stops', ['shipment_id', 'stop_type'], unique=True, postgresql_where=sa.text("status IN ('pending', 'arrived')"), sqlite_where=sa.text("status IN ('pending', 'arrived')"))
    op.add_column('shipments', sa.Column('pickup_window_start', sa.DateTime(timezone=True), nullable=True))
    op.add_column('shipments', sa.Column('pickup_window_end', sa.DateTime(timezone=True), nullable=True))
    op.add_column('shipments', sa.Column('delivery_window_start', sa.DateTime(timezone=True), nullable=True))
    op.add_column('shipments', sa.Column('delivery_window_end', sa.DateTime(timezone=True), nullable=True))
    op.add_column('vehicles', sa.Column('average_speed_kmh', sa.Numeric(precision=5, scale=1), nullable=True))
    op.add_column('vehicles', sa.Column('max_route_minutes', sa.Integer(), nullable=True))
    op.add_column('vehicles', sa.Column('max_parcel_weight_g', sa.Integer(), nullable=True))
    op.add_column('vehicles', sa.Column('max_parcel_length_mm', sa.Integer(), nullable=True))
    op.add_column('vehicles', sa.Column('volume_capacity_m3', sa.Numeric(precision=10, scale=3), nullable=True))
    op.add_column('vehicles', sa.Column('parcel_capacity', sa.Integer(), nullable=True))
    # Check constraints on existing tables: batch mode recreates the table on SQLite.
    for table, checks in (("shipments", SHIPMENT_CHECKS), ("vehicles", VEHICLE_CHECKS)):
        with op.batch_alter_table(table) as batch:
            for name, clause in checks.items():
                batch.create_check_constraint(name, clause)
    if op.get_bind().dialect.name == "postgresql":
        op.execute(GUARD_FUNCTION)
        for table, allowed in GUARDS.items():
            args = ", ".join(f"'{c}'" for c in allowed)
            op.execute(f"CREATE TRIGGER trg_{table}_guard BEFORE UPDATE OR DELETE ON {table} "
                       f"FOR EACH ROW EXECUTE FUNCTION courier_guard_immutable({args})")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for table in GUARDS:
            op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_guard ON {table}")
        op.execute("DROP FUNCTION IF EXISTS courier_guard_immutable()")
    for table, checks in (("shipments", SHIPMENT_CHECKS), ("vehicles", VEHICLE_CHECKS)):
        with op.batch_alter_table(table) as batch:
            for name in checks:
                batch.drop_constraint(name, type_="check")
    op.drop_column('vehicles', 'parcel_capacity')
    op.drop_column('vehicles', 'volume_capacity_m3')
    op.drop_column('vehicles', 'max_parcel_length_mm')
    op.drop_column('vehicles', 'max_parcel_weight_g')
    op.drop_column('vehicles', 'max_route_minutes')
    op.drop_column('vehicles', 'average_speed_kmh')
    op.drop_column('shipments', 'delivery_window_end')
    op.drop_column('shipments', 'delivery_window_start')
    op.drop_column('shipments', 'pickup_window_end')
    op.drop_column('shipments', 'pickup_window_start')
    op.drop_index('uq_dispatch_stops_open_shipment', table_name='dispatch_stops', postgresql_where=sa.text("status IN ('pending', 'arrived')"), sqlite_where=sa.text("status IN ('pending', 'arrived')"))
    op.drop_index('uq_dispatch_stops_live_sequence', table_name='dispatch_stops', postgresql_where=sa.text("status <> 'superseded'"), sqlite_where=sa.text("status <> 'superseded'"))
    op.drop_index('ix_dispatch_stops_org_dispatch', table_name='dispatch_stops')
    op.drop_table('dispatch_stops')
    op.drop_index('ix_dispatch_route_plan_stops_org_route', table_name='dispatch_route_plan_stops')
    op.drop_table('dispatch_route_plan_stops')
    op.drop_index('uq_dispatch_route_plan_routes_accepted_dispatch', table_name='dispatch_route_plan_routes', postgresql_where=sa.text("status = 'accepted'"), sqlite_where=sa.text("status = 'accepted'"))
    op.drop_index('ix_dispatch_route_plan_routes_org_dispatch', table_name='dispatch_route_plan_routes')
    op.drop_table('dispatch_route_plan_routes')
    op.drop_index('ix_dispatch_route_plans_org_created', table_name='dispatch_route_plans')
    op.drop_table('dispatch_route_plans')
    op.drop_table('depots')
