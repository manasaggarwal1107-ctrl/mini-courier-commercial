"""Customer portal (Phase 08): customers, customer portal accounts and invitations,
shipment ownership/origin/cancellation-request columns, the ``requested`` shipment
status, and the durable background job queue.

Data safety: additive; existing shipments get ``origin='staff'`` from the server
default and no customer. Downgrade refuses while any shipment or event uses the
``requested`` status (that would be silently lossy).

Revision ID: 20261128_0007
Revises: 20261128_0006
Create Date: 2026-11-28
"""
from alembic import op
import sqlalchemy as sa


revision = '20261128_0007'
down_revision = '20261128_0006'
branch_labels = None
depends_on = None

OLD_STATUSES = ("draft", "created", "awaiting_pickup", "picked_up", "at_facility", "in_transit", "out_for_delivery",
                "delivered", "delivery_failed", "returned", "cancelled")
NEW_STATUSES = ("draft", "requested") + OLD_STATUSES[1:]


def _in(column, values):
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _status_checks(values):
    with op.batch_alter_table("shipments") as batch:
        batch.drop_constraint("ck_shipments_status", type_="check")
        batch.create_check_constraint("ck_shipments_status", _in("status", values))
    with op.batch_alter_table("shipment_events") as batch:
        batch.drop_constraint("ck_shipment_events_status_to", type_="check")
        batch.create_check_constraint("ck_shipment_events_status_to", "status_to IS NULL OR " + _in("status_to", values))


def upgrade() -> None:
    op.create_table('background_jobs',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('job_type', sa.String(length=40), nullable=False),
    sa.Column('dedupe_key', sa.String(length=120), nullable=False),
    sa.Column('payload', sa.JSON(), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('attempts', sa.Integer(), nullable=False),
    sa.Column('max_attempts', sa.Integer(), nullable=False),
    sa.Column('run_after', sa.DateTime(timezone=True), nullable=False),
    sa.Column('locked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_error', sa.String(length=500), nullable=True),
    sa.Column('result', sa.JSON(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("job_type IN ('shipment_status_notification')", name='ck_background_jobs_type'),
    sa.CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed', 'skipped')", name='ck_background_jobs_status'),
    sa.CheckConstraint('attempts >= 0 AND max_attempts > 0', name='ck_background_jobs_attempts'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'job_type', 'dedupe_key', name='uq_background_jobs_dedupe')
    )
    op.create_index('ix_background_jobs_status_run_after', 'background_jobs', ['status', 'run_after'], unique=False)
    op.create_table('customers',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('customer_code', sa.String(length=32), nullable=False),
    sa.Column('name', sa.String(length=160), nullable=False),
    sa.Column('customer_type', sa.String(length=16), nullable=False),
    sa.Column('email', sa.String(length=254), nullable=True),
    sa.Column('phone', sa.String(length=32), nullable=True),
    sa.Column('tax_id', sa.String(length=32), nullable=True),
    sa.Column('billing_line1', sa.String(length=200), nullable=True),
    sa.Column('billing_line2', sa.String(length=200), nullable=True),
    sa.Column('billing_city', sa.String(length=100), nullable=True),
    sa.Column('billing_region', sa.String(length=100), nullable=True),
    sa.Column('billing_postal_code', sa.String(length=20), nullable=True),
    sa.Column('billing_country_code', sa.String(length=2), nullable=True),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('payment_terms_days', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('notes', sa.String(length=1000), nullable=True),
    sa.Column('version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("customer_type IN ('business', 'individual')", name='ck_customers_type'),
    sa.CheckConstraint("status IN ('active', 'suspended', 'archived')", name='ck_customers_status'),
    sa.CheckConstraint('billing_country_code IS NULL OR length(billing_country_code) = 2', name='ck_customers_country'),
    sa.CheckConstraint('length(currency) = 3', name='ck_customers_currency'),
    sa.CheckConstraint('payment_terms_days BETWEEN 0 AND 365', name='ck_customers_terms'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'customer_code', name='uq_customers_org_code'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_customers_org_id')
    )
    op.create_index('ix_customers_org_name', 'customers', ['organization_id', 'name'], unique=False)
    op.create_table('customer_accounts',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('customer_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('role', sa.String(length=16), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('notification_prefs', sa.JSON(), nullable=False),
    sa.Column('invited_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("role IN ('customer_admin', 'customer_user')", name='ck_customer_accounts_role'),
    sa.CheckConstraint("status IN ('active', 'revoked')", name='ck_customer_accounts_status'),
    sa.ForeignKeyConstraint(['invited_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['organization_id', 'customer_id'], ['customers.organization_id', 'customers.id'], name='fk_customer_accounts_customer', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_customer_accounts_org_id'),
    sa.UniqueConstraint('organization_id', 'user_id', name='uq_customer_accounts_org_user')
    )
    op.create_index('ix_customer_accounts_user', 'customer_accounts', ['user_id', 'status'], unique=False)
    op.create_table('customer_invitations',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('customer_id', sa.Uuid(), nullable=False),
    sa.Column('email', sa.String(length=254), nullable=False),
    sa.Column('role', sa.String(length=16), nullable=False),
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('invited_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('accepted_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('accepted_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("role IN ('customer_admin', 'customer_user')", name='ck_customer_invitations_role'),
    sa.CheckConstraint('email = lower(email)', name='ck_customer_invitations_email_lower'),
    sa.ForeignKeyConstraint(['accepted_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['invited_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['organization_id', 'customer_id'], ['customers.organization_id', 'customers.id'], name='fk_customer_invitations_customer', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('token_hash', name='uq_customer_invitations_token')
    )
    op.create_index('ix_customer_invitations_org_email', 'customer_invitations', ['organization_id', 'email'], unique=False)
    with op.batch_alter_table('shipments') as batch:
        batch.add_column(sa.Column('customer_id', sa.Uuid(), nullable=True))
        batch.add_column(sa.Column('origin', sa.String(length=16), server_default='staff', nullable=False))
        batch.add_column(sa.Column('cancellation_requested_at', sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column('cancellation_request_reason', sa.String(length=500), nullable=True))
        batch.create_foreign_key('fk_shipments_customer', 'customers', ['organization_id', 'customer_id'],
                                 ['organization_id', 'id'], ondelete='RESTRICT')
        batch.create_check_constraint('ck_shipments_origin', "origin IN ('staff', 'customer_portal', 'bulk', 'integration')")
    op.create_index('ix_shipments_org_customer_created', 'shipments', ['organization_id', 'customer_id', 'created_at'], unique=False)
    _status_checks(NEW_STATUSES)


def downgrade() -> None:
    bind = op.get_bind()
    used = bind.execute(sa.text("SELECT count(*) FROM shipments WHERE status = 'requested'")).scalar() +         bind.execute(sa.text("SELECT count(*) FROM shipment_events WHERE status_to = 'requested'")).scalar()
    if used:
        raise RuntimeError("Refusing to downgrade: shipments/events use the 'requested' status")
    _status_checks(OLD_STATUSES)
    op.drop_index('ix_shipments_org_customer_created', table_name='shipments')
    with op.batch_alter_table('shipments') as batch:
        batch.drop_constraint('ck_shipments_origin', type_='check')
        batch.drop_constraint('fk_shipments_customer', type_='foreignkey')
        batch.drop_column('cancellation_request_reason')
        batch.drop_column('cancellation_requested_at')
        batch.drop_column('origin')
        batch.drop_column('customer_id')
    op.drop_index('ix_customer_invitations_org_email', table_name='customer_invitations')
    op.drop_table('customer_invitations')
    op.drop_index('ix_customer_accounts_user', table_name='customer_accounts')
    op.drop_table('customer_accounts')
    op.drop_index('ix_customers_org_name', table_name='customers')
    op.drop_table('customers')
    op.drop_index('ix_background_jobs_status_run_after', table_name='background_jobs')
    op.drop_table('background_jobs')
