"""Phase 12: PostgreSQL Row-Level Security for tenant-owned tables.

Revision ID: 20261129_0009
Revises: 20261128_0008

* ENABLE ROW LEVEL SECURITY + policy ``tenant_isolation`` on every tenant-owned
  business table: a row is visible/writable only when its organization equals the
  transaction-local setting ``app.organization_id`` (missing setting -> nothing).
* Legacy planner child tables are admitted through their parent run.
* Two narrow SECURITY DEFINER functions for legitimate pre-tenant system paths:
  ``courier_tracking_organization(text)`` (public tracking: returns only an org id)
  and ``courier_claim_jobs(int)`` (worker: claims queued/stale jobs, returns ids).
  EXECUTE is revoked from PUBLIC; ``scripts/db_roles.py`` grants it to the
  runtime role.
* RLS is NOT forced: the table owner (migration role) keeps bypassing it, which is
  why the application must connect as a separate non-owner role.

SQLite (isolated tests only) has no RLS; this revision is a no-op there.
Rollback: ``alembic downgrade 20261128_0008`` disables RLS and drops the policies
and functions; no data is touched in either direction.

The table lists are frozen here on purpose (migrations must not depend on code
that may change later); ``app/db/tenancy.py`` mirrors them and a test checks both.
"""
from __future__ import annotations

from alembic import op

revision = "20261129_0009"
down_revision = "20261128_0008"
branch_labels = None
depends_on = None

CTX = "NULLIF(current_setting('app.organization_id', true), '')::uuid"

TENANT_TABLES = (
    "locations", "roads", "parcels", "planner_settings", "optimization_runs", "benchmark_runs",
    "addresses", "shipments", "shipment_parcels", "shipment_events",
    "couriers", "vehicles", "dispatches", "dispatch_assignments",
    "depots", "dispatch_route_plans", "dispatch_route_plan_routes", "dispatch_route_plan_stops", "dispatch_stops",
    "dispatch_events", "stored_objects", "delivery_proofs", "operational_exceptions",
    "customers", "background_jobs",
    "tax_rates", "tax_rate_components", "pricing_zones", "pricing_zone_rules", "rate_cards", "shipment_charges",
    "document_sequences", "invoices", "invoice_lines", "invoice_line_taxes", "credit_notes", "payments",
    "payment_allocations", "refunds",
)

CHILD_TABLES = {
    "route_plans": ("EXISTS (SELECT 1 FROM optimization_runs r WHERE r.id = route_plans.optimization_run_id "
                    "AND r.organization_id = {ctx})"),
    "route_stops": ("EXISTS (SELECT 1 FROM route_plans p JOIN optimization_runs r ON r.id = p.optimization_run_id "
                    "WHERE p.id = route_stops.route_plan_id AND r.organization_id = {ctx})"),
    "route_stop_parcels": ("EXISTS (SELECT 1 FROM route_stops s JOIN route_plans p ON p.id = s.route_plan_id "
                           "JOIN optimization_runs r ON r.id = p.optimization_run_id "
                           "WHERE s.id = route_stop_parcels.route_stop_id AND r.organization_id = {ctx})"),
}

FUNCTIONS = """
CREATE FUNCTION courier_tracking_organization(p_number text) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
    SELECT organization_id FROM shipments
    WHERE tracking_number = p_number AND status <> 'draft'
    LIMIT 1
$$;
REVOKE ALL ON FUNCTION courier_tracking_organization(text) FROM PUBLIC;

CREATE FUNCTION courier_claim_jobs(p_limit integer, p_stale_seconds integer DEFAULT 900)
RETURNS TABLE (job_id uuid, organization_id uuid)
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp AS $$
    WITH claimable AS (
        SELECT j.id FROM background_jobs j
        WHERE (j.status = 'queued' AND j.run_after <= now())
           OR (j.status = 'running' AND j.locked_at < now() - make_interval(secs => greatest(p_stale_seconds, 60)))
        ORDER BY j.created_at
        LIMIT least(greatest(p_limit, 1), 100)
        FOR UPDATE SKIP LOCKED
    )
    UPDATE background_jobs b SET status = 'running', locked_at = now()
    FROM claimable WHERE b.id = claimable.id
    RETURNING b.id, b.organization_id
$$;
REVOKE ALL ON FUNCTION courier_claim_jobs(integer, integer) FROM PUBLIC;

CREATE FUNCTION courier_job_health()
RETURNS TABLE (queued bigint, running bigint, stale_running bigint, dead_letter bigint, oldest_queued_seconds integer)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
    SELECT count(*) FILTER (WHERE status = 'queued'),
           count(*) FILTER (WHERE status = 'running'),
           count(*) FILTER (WHERE status = 'running' AND locked_at < now() - interval '15 minutes'),
           count(*) FILTER (WHERE status = 'failed'),
           coalesce(extract(epoch FROM now() - min(run_after) FILTER (WHERE status = 'queued'))::integer, 0)
    FROM background_jobs
$$;
REVOKE ALL ON FUNCTION courier_job_health() FROM PUBLIC;
"""


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_isolation ON {table} "
                   f"USING (organization_id = {CTX}) WITH CHECK (organization_id = {CTX})")
    for table, expr in CHILD_TABLES.items():
        clause = expr.format(ctx=CTX)
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_isolation ON {table} USING ({clause}) WITH CHECK ({clause})")
    op.execute(FUNCTIONS)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP FUNCTION IF EXISTS courier_job_health()")
    op.execute("DROP FUNCTION IF EXISTS courier_claim_jobs(integer, integer)")
    op.execute("DROP FUNCTION IF EXISTS courier_tracking_organization(text)")
    for table in (*TENANT_TABLES, *CHILD_TABLES):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
