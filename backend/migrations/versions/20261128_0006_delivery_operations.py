"""Delivery operations (Phase 07): dispatch events, proofs of delivery, stored-object
metadata, operational exceptions, idempotency records, shared rate-limit buckets and
dispatch/stop context on shipment events.

Additive only; no backfill (new shipment_events columns are nullable). PostgreSQL
triggers make dispatch_events append-only and delivery_proofs/stored_objects
immutable (only ON DELETE SET NULL of the user reference is permitted).

Revision ID: 20261128_0006
Revises: 20261128_0005
Create Date: 2026-11-28
"""
from alembic import op
import sqlalchemy as sa


revision = '20261128_0006'
down_revision = '20261128_0005'
branch_labels = None
depends_on = None

IMMUTABLE = {"dispatch_events": ["actor_user_id"], "delivery_proofs": ["recorded_by_user_id"],
             "stored_objects": ["uploaded_by_user_id"]}


def upgrade() -> None:
    op.create_table('rate_limit_buckets',
    sa.Column('key_hash', sa.String(length=64), nullable=False),
    sa.Column('window_start', sa.BigInteger(), nullable=False),
    sa.Column('hits', sa.Integer(), nullable=False),
    sa.Column('expires_at', sa.BigInteger(), nullable=False),
    sa.PrimaryKeyConstraint('key_hash', 'window_start')
    )
    op.create_index(op.f('ix_rate_limit_buckets_expires_at'), 'rate_limit_buckets', ['expires_at'], unique=False)
    op.create_table('idempotency_records',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=True),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('scope', sa.String(length=80), nullable=False),
    sa.Column('idempotency_key', sa.String(length=100), nullable=False),
    sa.Column('request_hash', sa.String(length=64), nullable=False),
    sa.Column('response_status', sa.Integer(), nullable=False),
    sa.Column('response_body', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('user_id', 'scope', 'idempotency_key', name='uq_idempotency_records_key')
    )
    op.create_index('ix_idempotency_records_created', 'idempotency_records', ['created_at'], unique=False)
    op.create_table('stored_objects',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('purpose', sa.String(length=24), nullable=False),
    sa.Column('storage_backend', sa.String(length=24), nullable=False),
    sa.Column('object_key', sa.String(length=200), nullable=False),
    sa.Column('content_type', sa.String(length=40), nullable=False),
    sa.Column('size_bytes', sa.Integer(), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('uploaded_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("content_type IN ('image/png', 'image/jpeg')", name='ck_stored_objects_content_type'),
    sa.CheckConstraint("purpose IN ('pod_signature', 'pod_photo')", name='ck_stored_objects_purpose'),
    sa.CheckConstraint('size_bytes > 0', name='ck_stored_objects_size'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['uploaded_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_stored_objects_org_id'),
    sa.UniqueConstraint('storage_backend', 'object_key', name='uq_stored_objects_key')
    )
    op.create_table('delivery_proofs',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('shipment_id', sa.Uuid(), nullable=False),
    sa.Column('dispatch_id', sa.Uuid(), nullable=True),
    sa.Column('dispatch_stop_id', sa.Uuid(), nullable=True),
    sa.Column('recipient_name', sa.String(length=120), nullable=False),
    sa.Column('recipient_relationship', sa.String(length=60), nullable=True),
    sa.Column('confirmed', sa.Boolean(), nullable=False),
    sa.Column('signature_object_id', sa.Uuid(), nullable=True),
    sa.Column('photo_object_id', sa.Uuid(), nullable=True),
    sa.Column('delivered_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('latitude', sa.Numeric(precision=9, scale=6), nullable=True),
    sa.Column('longitude', sa.Numeric(precision=9, scale=6), nullable=True),
    sa.Column('notes', sa.String(length=500), nullable=True),
    sa.Column('recorded_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint('latitude IS NULL OR latitude BETWEEN -90 AND 90', name='ck_delivery_proofs_latitude'),
    sa.CheckConstraint('longitude IS NULL OR longitude BETWEEN -180 AND 180', name='ck_delivery_proofs_longitude'),
    sa.ForeignKeyConstraint(['organization_id', 'dispatch_id'], ['dispatches.organization_id', 'dispatches.id'], name='fk_delivery_proofs_dispatch', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'dispatch_stop_id'], ['dispatch_stops.organization_id', 'dispatch_stops.id'], name='fk_delivery_proofs_stop', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'photo_object_id'], ['stored_objects.organization_id', 'stored_objects.id'], name='fk_delivery_proofs_photo', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'shipment_id'], ['shipments.organization_id', 'shipments.id'], name='fk_delivery_proofs_shipment', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'signature_object_id'], ['stored_objects.organization_id', 'stored_objects.id'], name='fk_delivery_proofs_signature', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['recorded_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_delivery_proofs_org_id'),
    sa.UniqueConstraint('shipment_id', name='uq_delivery_proofs_shipment')
    )
    op.create_table('dispatch_events',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('dispatch_id', sa.Uuid(), nullable=False),
    sa.Column('dispatch_stop_id', sa.Uuid(), nullable=True),
    sa.Column('shipment_id', sa.Uuid(), nullable=True),
    sa.Column('event_type', sa.String(length=32), nullable=False),
    sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('latitude', sa.Numeric(precision=9, scale=6), nullable=True),
    sa.Column('longitude', sa.Numeric(precision=9, scale=6), nullable=True),
    sa.Column('actor_user_id', sa.Uuid(), nullable=True),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('idempotency_key', sa.String(length=100), nullable=True),
    sa.Column('details', sa.JSON(), nullable=False),
    sa.CheckConstraint("event_type IN ('run_started', 'stop_arrived', 'stop_departed', 'pickup_completed', 'delivery_completed', 'delivery_failed', 'exception_reported', 'returned_to_depot', 'run_completed')", name='ck_dispatch_events_type'),
    sa.CheckConstraint("source IN ('courier', 'user', 'system', 'integration')", name='ck_dispatch_events_source'),
    sa.CheckConstraint('latitude IS NULL OR latitude BETWEEN -90 AND 90', name='ck_dispatch_events_latitude'),
    sa.CheckConstraint('longitude IS NULL OR longitude BETWEEN -180 AND 180', name='ck_dispatch_events_longitude'),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['organization_id', 'dispatch_id'], ['dispatches.organization_id', 'dispatches.id'], name='fk_dispatch_events_dispatch', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'dispatch_stop_id'], ['dispatch_stops.organization_id', 'dispatch_stops.id'], name='fk_dispatch_events_stop', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'shipment_id'], ['shipments.organization_id', 'shipments.id'], name='fk_dispatch_events_shipment', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_dispatch_events_org_dispatch_time', 'dispatch_events', ['organization_id', 'dispatch_id', 'occurred_at'], unique=False)
    op.create_table('operational_exceptions',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('exception_type', sa.String(length=24), nullable=False),
    sa.Column('severity', sa.String(length=8), nullable=False),
    sa.Column('status', sa.String(length=8), nullable=False),
    sa.Column('shipment_id', sa.Uuid(), nullable=True),
    sa.Column('dispatch_id', sa.Uuid(), nullable=True),
    sa.Column('dispatch_stop_id', sa.Uuid(), nullable=True),
    sa.Column('description', sa.String(length=500), nullable=False),
    sa.Column('reported_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('resolved_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('resolution_note', sa.String(length=500), nullable=True),
    sa.CheckConstraint("exception_type IN ('delivery_failed', 'recipient_unavailable', 'address_issue', 'damaged', 'vehicle_issue', 'delay', 'refused', 'other')", name='ck_operational_exceptions_type'),
    sa.CheckConstraint("severity IN ('low', 'medium', 'high')", name='ck_operational_exceptions_severity'),
    sa.CheckConstraint("status IN ('open', 'resolved')", name='ck_operational_exceptions_status'),
    sa.ForeignKeyConstraint(['organization_id', 'dispatch_id'], ['dispatches.organization_id', 'dispatches.id'], name='fk_operational_exceptions_dispatch', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'dispatch_stop_id'], ['dispatch_stops.organization_id', 'dispatch_stops.id'], name='fk_operational_exceptions_stop', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'shipment_id'], ['shipments.organization_id', 'shipments.id'], name='fk_operational_exceptions_shipment', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['reported_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['resolved_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_operational_exceptions_org_id')
    )
    op.create_index('ix_operational_exceptions_org_status', 'operational_exceptions', ['organization_id', 'status', 'created_at'], unique=False)
    with op.batch_alter_table('shipment_events') as batch:
        batch.add_column(sa.Column('dispatch_id', sa.Uuid(), nullable=True))
        batch.add_column(sa.Column('dispatch_stop_id', sa.Uuid(), nullable=True))
        batch.create_foreign_key('fk_shipment_events_dispatch', 'dispatches', ['organization_id', 'dispatch_id'],
                                 ['organization_id', 'id'], ondelete='RESTRICT')
        batch.create_foreign_key('fk_shipment_events_stop', 'dispatch_stops', ['organization_id', 'dispatch_stop_id'],
                                 ['organization_id', 'id'], ondelete='RESTRICT')
    op.create_index('ix_shipment_events_org_type_time', 'shipment_events', ['organization_id', 'event_type', 'occurred_at'])
    if op.get_bind().dialect.name == "postgresql":
        # courier_guard_immutable() is created by 20261128_0005.
        for table, allowed in IMMUTABLE.items():
            args = ", ".join(f"'{c}'" for c in allowed)
            op.execute(f"CREATE TRIGGER trg_{table}_guard BEFORE UPDATE OR DELETE ON {table} "
                       f"FOR EACH ROW EXECUTE FUNCTION courier_guard_immutable({args})")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for table in IMMUTABLE:
            op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_guard ON {table}")
    op.drop_index('ix_shipment_events_org_type_time', table_name='shipment_events')
    with op.batch_alter_table('shipment_events') as batch:
        batch.drop_constraint('fk_shipment_events_stop', type_='foreignkey')
        batch.drop_constraint('fk_shipment_events_dispatch', type_='foreignkey')
        batch.drop_column('dispatch_stop_id')
        batch.drop_column('dispatch_id')
    op.drop_index('ix_operational_exceptions_org_status', table_name='operational_exceptions')
    op.drop_table('operational_exceptions')
    op.drop_index('ix_dispatch_events_org_dispatch_time', table_name='dispatch_events')
    op.drop_table('dispatch_events')
    op.drop_table('delivery_proofs')
    op.drop_table('stored_objects')
    op.drop_index('ix_idempotency_records_created', table_name='idempotency_records')
    op.drop_table('idempotency_records')
    op.drop_index(op.f('ix_rate_limit_buckets_expires_at'), table_name='rate_limit_buckets')
    op.drop_table('rate_limit_buckets')
