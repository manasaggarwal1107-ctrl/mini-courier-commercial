"""Phases 13-15: AI audit trail, API keys and webhooks, plans/subscriptions/usage, support access.

Revision ID: 20261129_0010
Revises: 20261129_0009

* New tenant tables (RLS_TABLES) get RLS policy ``tenant_isolation`` like revision 0009.
* ``plans`` (global catalogue) is seeded with five CONCEPT plans: limits and features only;
  prices are NULL and ``price_status='draft'`` until the owner approves commercial prices.
* ``billing_events`` is global (provider webhook dedupe before a tenant is known).
* ``background_jobs.job_type`` gains ``webhook_delivery``.
* SECURITY DEFINER helpers (EXECUTE revoked from PUBLIC; granted by scripts/db_roles.py):
  ``courier_api_key_lookup(text)`` -> (key id, organization id) for API-key authentication;
  ``courier_platform_org_summary()`` -> per-organization AGGREGATES for platform operators
  (no business content).
Downgrade drops only what this revision created (its data is lost by design) and restores
the job-type constraint after deleting webhook jobs.
"""
import uuid

from alembic import op
import sqlalchemy as sa

CTX = "NULLIF(current_setting('app.organization_id', true), '')::uuid"
RLS_TABLES = ("ai_audit_records", "api_keys", "webhook_endpoints", "webhook_deliveries", "subscriptions",
              "usage_records", "support_access_grants", "organization_requests")
OLD_JOB_TYPES = "job_type IN ('shipment_status_notification')"
NEW_JOB_TYPES = "job_type IN ('shipment_status_notification', 'webhook_delivery')"

ALL_FEATURES = {"analytics": True, "customer_portal": True, "advanced_routing": True, "api_access": True,
                "webhooks": True, "ai_insights": True}
PLANS = [
    ("trial", "Trial", 0, {"users": 5, "shipments_per_month": 500, "couriers": 10, "vehicles": 10,
                           "storage_mb": 500, "api_requests_per_day": 1000, "ai_requests_per_month": 200},
     ALL_FEATURES, "community", False),
    ("starter", "Starter", 1, {"users": 5, "shipments_per_month": 1000, "couriers": 10, "vehicles": 10,
                               "storage_mb": 1000, "api_requests_per_day": 0, "ai_requests_per_month": 0},
     {**ALL_FEATURES, "advanced_routing": False, "api_access": False, "webhooks": False, "ai_insights": False},
     "email", True),
    ("professional", "Professional", 2, {"users": 25, "shipments_per_month": 10000, "couriers": 50, "vehicles": 50,
                                         "storage_mb": 10000, "api_requests_per_day": 50000,
                                         "ai_requests_per_month": 2000}, ALL_FEATURES, "email_priority", True),
    ("business", "Business", 3, {"users": 100, "shipments_per_month": 50000, "couriers": 250, "vehicles": 250,
                                 "storage_mb": 50000, "api_requests_per_day": 250000,
                                 "ai_requests_per_month": 10000}, ALL_FEATURES, "business_hours", True),
    ("enterprise", "Enterprise", 4, {"users": None, "shipments_per_month": None, "couriers": None, "vehicles": None,
                                     "storage_mb": None, "api_requests_per_day": None,
                                     "ai_requests_per_month": None}, ALL_FEATURES, "dedicated", True),
]

FUNCTIONS = """
CREATE FUNCTION courier_api_key_lookup(p_hash text) RETURNS TABLE (key_id uuid, organization_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
    SELECT id, organization_id FROM api_keys
    WHERE key_hash = p_hash AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())
$$;
REVOKE ALL ON FUNCTION courier_api_key_lookup(text) FROM PUBLIC;

CREATE FUNCTION courier_platform_org_summary()
RETURNS TABLE (organization_id uuid, plan_code text, subscription_status text, trial_ends_at timestamptz,
               shipments_this_month bigint, api_requests_this_month bigint, ai_requests_this_month bigint,
               active_api_keys bigint, active_webhooks bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
    SELECT o.id, p.code::text, s.status::text, s.trial_ends_at,
           coalesce((SELECT sum(u.quantity) FROM usage_records u WHERE u.organization_id = o.id
                     AND u.metric = 'shipments' AND u.occurred_on >= date_trunc('month', now())), 0)::bigint,
           coalesce((SELECT sum(u.quantity) FROM usage_records u WHERE u.organization_id = o.id
                     AND u.metric = 'api_requests' AND u.occurred_on >= date_trunc('month', now())), 0)::bigint,
           coalesce((SELECT sum(u.quantity) FROM usage_records u WHERE u.organization_id = o.id
                     AND u.metric = 'ai_requests' AND u.occurred_on >= date_trunc('month', now())), 0)::bigint,
           (SELECT count(*) FROM api_keys k WHERE k.organization_id = o.id AND k.revoked_at IS NULL),
           (SELECT count(*) FROM webhook_endpoints w WHERE w.organization_id = o.id AND w.active)
    FROM organizations o
    LEFT JOIN subscriptions s ON s.organization_id = o.id
    LEFT JOIN plans p ON p.id = s.plan_id
$$;
REVOKE ALL ON FUNCTION courier_platform_org_summary() FROM PUBLIC;
"""

revision = '20261129_0010'
down_revision = '20261129_0009'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('plans',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('code', sa.String(length=32), nullable=False),
    sa.Column('name', sa.String(length=60), nullable=False),
    sa.Column('monthly_price_minor', sa.BigInteger(), nullable=True),
    sa.Column('annual_price_minor', sa.BigInteger(), nullable=True),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('price_status', sa.String(length=16), nullable=False),
    sa.Column('limits', sa.JSON(), nullable=False),
    sa.Column('features', sa.JSON(), nullable=False),
    sa.Column('support_level', sa.String(length=32), nullable=False),
    sa.Column('public', sa.Boolean(), nullable=False),
    sa.Column('sort_order', sa.Integer(), nullable=False),
    sa.CheckConstraint("price_status IN ('draft', 'approved')", name='ck_plans_price_status'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('code', name='uq_plans_code')
    )
    op.create_table('ai_audit_records',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('feature', sa.String(length=32), nullable=False),
    sa.Column('requested_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('input_refs', sa.JSON(), nullable=False),
    sa.Column('provider', sa.String(length=40), nullable=False),
    sa.Column('model_version', sa.String(length=80), nullable=False),
    sa.Column('output', sa.JSON(), nullable=False),
    sa.Column('confidence', sa.String(length=16), nullable=True),
    sa.Column('data_quality', sa.JSON(), nullable=False),
    sa.Column('recommended_action', sa.String(length=40), nullable=True),
    sa.Column('approval_status', sa.String(length=16), nullable=False),
    sa.Column('decided_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('decision_note', sa.String(length=500), nullable=True),
    sa.Column('final_action', sa.String(length=60), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("approval_status IN ('not_required', 'pending', 'approved', 'rejected')", name='ck_ai_audit_records_approval'),
    sa.CheckConstraint("feature IN ('eta_risk', 'exception_triage', 'analytics_question', 'volume_forecast')", name='ck_ai_audit_records_feature'),
    sa.ForeignKeyConstraint(['decided_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['requested_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_ai_audit_records_org_id')
    )
    op.create_index('ix_ai_audit_records_org_created', 'ai_audit_records', ['organization_id', 'created_at'], unique=False)
    op.create_table('api_keys',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('prefix', sa.String(length=16), nullable=False),
    sa.Column('key_hash', sa.String(length=64), nullable=False),
    sa.Column('scopes', sa.JSON(), nullable=False),
    sa.Column('created_by_user_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('key_hash', name='uq_api_keys_hash'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_api_keys_org_id')
    )
    op.create_index('ix_api_keys_org', 'api_keys', ['organization_id', 'revoked_at'], unique=False)
    op.create_table('billing_events',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('provider', sa.String(length=24), nullable=False),
    sa.Column('event_id', sa.String(length=120), nullable=False),
    sa.Column('event_type', sa.String(length=60), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=True),
    sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('outcome', sa.String(length=40), nullable=False),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('provider', 'event_id', name='uq_billing_events_provider_event')
    )
    op.create_table('organization_requests',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('request_type', sa.String(length=24), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('reason', sa.String(length=500), nullable=True),
    sa.Column('requested_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("request_type IN ('data_export', 'account_closure')", name='ck_organization_requests_type'),
    sa.CheckConstraint("status IN ('open', 'completed', 'withdrawn')", name='ck_organization_requests_status'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['requested_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_organization_requests_org_id')
    )
    op.create_table('subscriptions',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('plan_id', sa.Uuid(), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('billing_interval', sa.String(length=8), nullable=False),
    sa.Column('trial_ends_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('current_period_start', sa.DateTime(timezone=True), nullable=False),
    sa.Column('current_period_end', sa.DateTime(timezone=True), nullable=False),
    sa.Column('past_due_since', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cancel_at_period_end', sa.Boolean(), nullable=False),
    sa.Column('pending_plan_id', sa.Uuid(), nullable=True),
    sa.Column('provider', sa.String(length=24), nullable=False),
    sa.Column('provider_reference', sa.String(length=120), nullable=True),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("billing_interval IN ('month', 'year')", name='ck_subscriptions_interval'),
    sa.CheckConstraint("status IN ('trialing', 'active', 'past_due', 'suspended', 'cancelled')", name='ck_subscriptions_status'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['pending_plan_id'], ['plans.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['plan_id'], ['plans.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_subscriptions_org_id'),
    sa.UniqueConstraint('organization_id', name='uq_subscriptions_org')
    )
    op.create_table('support_access_grants',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('reason', sa.String(length=300), nullable=False),
    sa.Column('granted_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['granted_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_support_access_grants_org_id')
    )
    op.create_index('ix_support_access_grants_org', 'support_access_grants', ['organization_id', 'expires_at'], unique=False)
    op.create_table('usage_records',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('metric', sa.String(length=32), nullable=False),
    sa.Column('kind', sa.String(length=8), nullable=False),
    sa.Column('dedupe_key', sa.String(length=120), nullable=False),
    sa.Column('quantity', sa.BigInteger(), nullable=False),
    sa.Column('occurred_on', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("kind IN ('event', 'counter')", name='ck_usage_records_kind'),
    sa.CheckConstraint("metric IN ('shipments', 'api_requests', 'ai_requests', 'webhook_deliveries', 'storage_bytes')", name='ck_usage_records_metric'),
    sa.CheckConstraint('quantity >= 0', name='ck_usage_records_quantity'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_usage_records_org_id'),
    sa.UniqueConstraint('organization_id', 'metric', 'dedupe_key', name='uq_usage_records_dedupe')
    )
    op.create_index('ix_usage_records_org_metric_time', 'usage_records', ['organization_id', 'metric', 'occurred_on'], unique=False)
    op.create_table('webhook_endpoints',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('url', sa.String(length=500), nullable=False),
    sa.Column('description', sa.String(length=200), nullable=True),
    sa.Column('events', sa.JSON(), nullable=False),
    sa.Column('active', sa.Boolean(), nullable=False),
    sa.Column('secret_generation', sa.Integer(), nullable=False),
    sa.Column('created_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('disabled_reason', sa.String(length=200), nullable=True),
    sa.CheckConstraint('secret_generation > 0', name='ck_webhook_endpoints_generation'),
    sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_webhook_endpoints_org_id')
    )
    op.create_index('ix_webhook_endpoints_org', 'webhook_endpoints', ['organization_id', 'active'], unique=False)
    op.create_table('webhook_deliveries',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('endpoint_id', sa.Uuid(), nullable=False),
    sa.Column('event_id', sa.String(length=64), nullable=False),
    sa.Column('event_type', sa.String(length=40), nullable=False),
    sa.Column('attempt', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('response_status', sa.Integer(), nullable=True),
    sa.Column('error', sa.String(length=300), nullable=True),
    sa.Column('duration_ms', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("status IN ('succeeded', 'failed')", name='ck_webhook_deliveries_status'),
    sa.ForeignKeyConstraint(['organization_id', 'endpoint_id'], ['webhook_endpoints.organization_id', 'webhook_endpoints.id'], name='fk_webhook_deliveries_endpoint', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_webhook_deliveries_org_id')
    )
    op.create_index('ix_webhook_deliveries_endpoint', 'webhook_deliveries', ['organization_id', 'endpoint_id', 'created_at'], unique=False)
    plans = sa.table("plans", sa.column("id", sa.Uuid()), sa.column("code", sa.String()), sa.column("name", sa.String()),
                     sa.column("monthly_price_minor", sa.BigInteger()), sa.column("annual_price_minor", sa.BigInteger()),
                     sa.column("currency", sa.String()), sa.column("price_status", sa.String()),
                     sa.column("limits", sa.JSON()), sa.column("features", sa.JSON()),
                     sa.column("support_level", sa.String()), sa.column("public", sa.Boolean()),
                     sa.column("sort_order", sa.Integer()))
    op.bulk_insert(plans, [{"id": uuid.uuid5(uuid.NAMESPACE_URL, f"mini-courier/plan/{code}"), "code": code, "name": name,
                            "monthly_price_minor": None, "annual_price_minor": None, "currency": "USD",
                            "price_status": "draft", "limits": limits, "features": features,
                            "support_level": support, "public": public, "sort_order": order}
                           for code, name, order, limits, features, support, public in PLANS])
    with op.batch_alter_table("background_jobs") as batch:
        batch.drop_constraint("ck_background_jobs_type", type_="check")
        batch.create_check_constraint("ck_background_jobs_type", NEW_JOB_TYPES)
    if op.get_bind().dialect.name == "postgresql":
        for table in RLS_TABLES:
            op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"CREATE POLICY tenant_isolation ON {table} "
                       f"USING (organization_id = {CTX}) WITH CHECK (organization_id = {CTX})")
        op.execute(FUNCTIONS)


def _refuse_if_data(tables: tuple[str, ...]) -> None:
    """Downgrading would DROP these tables; refuse while they hold business records (never silently lossy)."""
    bind = op.get_bind()          # migrations run as the table owner, which RLS does not restrict
    from sqlalchemy import text as _text
    populated = [t for t in tables if bind.execute(_text(f"SELECT EXISTS (SELECT 1 FROM {t})")).scalar()]
    if populated:
        raise RuntimeError("Refusing to downgrade: these tables still contain records and would be dropped: "
                           + ", ".join(populated) + ". Export/archive them first; nothing was changed.")


def downgrade() -> None:
    _refuse_if_data(('subscriptions', 'usage_records', 'ai_audit_records', 'api_keys', 'webhook_endpoints', 'webhook_deliveries', 'support_access_grants', 'organization_requests', 'billing_events'))
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS courier_platform_org_summary()")
        op.execute("DROP FUNCTION IF EXISTS courier_api_key_lookup(text)")
    op.execute("DELETE FROM background_jobs WHERE job_type = 'webhook_delivery'")
    with op.batch_alter_table("background_jobs") as batch:
        batch.drop_constraint("ck_background_jobs_type", type_="check")
        batch.create_check_constraint("ck_background_jobs_type", OLD_JOB_TYPES)
    op.drop_index('ix_webhook_deliveries_endpoint', table_name='webhook_deliveries')
    op.drop_table('webhook_deliveries')
    op.drop_index('ix_webhook_endpoints_org', table_name='webhook_endpoints')
    op.drop_table('webhook_endpoints')
    op.drop_index('ix_usage_records_org_metric_time', table_name='usage_records')
    op.drop_table('usage_records')
    op.drop_index('ix_support_access_grants_org', table_name='support_access_grants')
    op.drop_table('support_access_grants')
    op.drop_table('subscriptions')
    op.drop_table('organization_requests')
    op.drop_table('billing_events')
    op.drop_index('ix_api_keys_org', table_name='api_keys')
    op.drop_table('api_keys')
    op.drop_index('ix_ai_audit_records_org_created', table_name='ai_audit_records')
    op.drop_table('ai_audit_records')
    op.drop_table('plans')
