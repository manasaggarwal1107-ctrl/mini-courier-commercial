"""Database-enforced tenant isolation (Phase 12): PostgreSQL Row-Level Security.

Model
-----
* Tenant-owned tables have RLS enabled (migration ``20261129_0009``). Their policy
  admits a row only when ``organization_id`` equals the transaction-local setting
  ``app.organization_id``; with no setting, no row is visible and no row can be
  written. Child tables without their own ``organization_id`` (the legacy planner
  ``route_plans``/``route_stops``/``route_stop_parcels``) are admitted through
  their parent run.
* The setting is applied with ``set_config(..., is_local => true)``, i.e. it is
  scoped to the current transaction and disappears at COMMIT/ROLLBACK, so a pooled
  connection can never carry one request's tenant into the next request.
* :func:`bind_tenant` records the organization on the SQLAlchemy ``Session`` and
  applies it immediately; an ``after_begin`` listener re-applies it to every later
  transaction of the same session (e.g. after an intermediate commit).
* The runtime role must not own the tables, be a superuser or hold BYPASSRLS
  (owners and superusers bypass RLS). :func:`runtime_role_report` inspects this
  and the application refuses to start in preview/production when it is unsafe.

Identity tables (users, sessions, organizations, memberships, invitations,
customer portal accounts/invitations), the platform audit log, idempotency
records and rate-limit buckets are deliberately NOT under RLS: they are read
before a tenant exists (sign-in, invitation acceptance, organization picker)
and are protected by the application layer. See
``docs/architecture/SECURITY_ARCHITECTURE.md`` for the full rationale.

Cross-tenant system lookups that are legitimately needed before a tenant is
known are provided as narrow ``SECURITY DEFINER`` functions that return only an
identifier (public tracking) or claim queue rows (worker); the caller must then
bind that tenant before reading any business data.
"""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator, Optional

from sqlalchemy import Engine, event, text
from sqlalchemy.orm import Session, sessionmaker

TENANT_SETTING = "app.organization_id"
_INFO_KEY = "tenant_org_id"

# Tables with NOT NULL organization_id protected directly by policy ``tenant_isolation``.
RLS_TENANT_TABLES: tuple[str, ...] = (
    # planner (0001/0002)
    "locations", "roads", "parcels", "planner_settings", "optimization_runs", "benchmark_runs",
    # shipments (0003)
    "addresses", "shipments", "shipment_parcels", "shipment_events",
    # fleet & dispatch (0004)
    "couriers", "vehicles", "dispatches", "dispatch_assignments",
    # routing (0005)
    "depots", "dispatch_route_plans", "dispatch_route_plan_routes", "dispatch_route_plan_stops", "dispatch_stops",
    # delivery operations (0006)
    "dispatch_events", "stored_objects", "delivery_proofs", "operational_exceptions",
    # customer portal business data (0007)
    "customers", "background_jobs",
    # finance (0008)
    "tax_rates", "tax_rate_components", "pricing_zones", "pricing_zone_rules", "rate_cards", "shipment_charges",
    "document_sequences", "invoices", "invoice_lines", "invoice_line_taxes", "credit_notes", "payments",
    "payment_allocations", "refunds",
)

# Phase 13-15 tenant tables (migration 20261129_0010, policy ``tenant_isolation``).
RLS_PLATFORM_TABLES: tuple[str, ...] = ("ai_audit_records", "api_keys", "webhook_endpoints", "webhook_deliveries",
                                        "subscriptions", "usage_records", "support_access_grants",
                                        "organization_requests")

# Child tables admitted through their parent (no organization_id column of their own).
RLS_CHILD_TABLES: dict[str, str] = {
    "route_plans": ("EXISTS (SELECT 1 FROM optimization_runs r WHERE r.id = route_plans.optimization_run_id "
                    "AND r.organization_id = {ctx})"),
    "route_stops": ("EXISTS (SELECT 1 FROM route_plans p JOIN optimization_runs r ON r.id = p.optimization_run_id "
                    "WHERE p.id = route_stops.route_plan_id AND r.organization_id = {ctx})"),
    "route_stop_parcels": ("EXISTS (SELECT 1 FROM route_stops s JOIN route_plans p ON p.id = s.route_plan_id "
                           "JOIN optimization_runs r ON r.id = p.optimization_run_id "
                           "WHERE s.id = route_stop_parcels.route_stop_id AND r.organization_id = {ctx})"),
}

# Tables that carry organization_id but are intentionally application-enforced (reason in module docstring).
RLS_EXEMPT_TABLES: dict[str, str] = {
    "organization_memberships": "identity: resolved before tenant context exists",
    "organization_invitations": "identity: accepted by token before tenant context exists",
    "customer_accounts": "identity: portal account picker lists accounts across organizations",
    "customer_invitations": "identity: accepted by token before tenant context exists",
    "audit_events": "nullable organization (platform/security events); append-only trigger",
    "idempotency_records": "keyed by user; nullable organization",
    "billing_events": "global provider webhook dedupe, recorded before a tenant is resolved",
}

CONTEXT_SQL = f"NULLIF(current_setting('{TENANT_SETTING}', true), '')::uuid"


def _is_postgres(session_or_conn: Any) -> bool:
    bind = session_or_conn.get_bind() if isinstance(session_or_conn, Session) else session_or_conn
    return bind.dialect.name == "postgresql"


def _apply(connection: Any, org_id: Optional[uuid.UUID]) -> None:
    connection.execute(text("SELECT set_config(:name, :value, true)"),
                       {"name": TENANT_SETTING, "value": str(org_id) if org_id else ""})


def bind_tenant(session: Session, organization_id: uuid.UUID) -> None:
    """Scope this session (current and later transactions) to one organization."""
    if organization_id is None:
        raise RuntimeError("bind_tenant requires an organization id")
    session.info[_INFO_KEY] = organization_id
    if _is_postgres(session) and session.in_transaction():
        _apply(session.connection(), organization_id)


@contextmanager
def tenant_scope(session: Session, organization_id: uuid.UUID) -> Iterator[None]:
    """Temporarily scope the session to ``organization_id`` and restore the previous scope.

    Used only where the caller already holds a verified per-organization grant
    (e.g. listing the signed-in user's own customer accounts across organizations).
    """
    previous = session.info.get(_INFO_KEY)
    bind_tenant(session, organization_id)
    try:
        yield
        # Pending changes must reach the database while THIS tenant is in force
        # (with autoflush off they would otherwise be written later under another scope).
        session.flush()
    finally:
        if previous is None:
            session.info.pop(_INFO_KEY, None)
            if _is_postgres(session) and session.in_transaction():
                _apply(session.connection(), None)
        else:
            bind_tenant(session, previous)


def current_tenant(session: Session) -> Optional[uuid.UUID]:
    return session.info.get(_INFO_KEY)


@event.listens_for(Session, "after_begin")
def _reapply_tenant(session: Session, _transaction: Any, connection: Any) -> None:
    org = session.info.get(_INFO_KEY)
    if org is not None and connection.dialect.name == "postgresql":
        _apply(connection, org)


def tenant_sessionmaker(sessions: sessionmaker[Session], organization_id: uuid.UUID) -> sessionmaker[Session]:
    """A session factory whose sessions are bound to ``organization_id`` from their first transaction."""
    kw = dict(sessions.kw)
    kw["info"] = {**(kw.get("info") or {}), _INFO_KEY: organization_id}
    return sessionmaker(class_=sessions.class_, **kw)


def tracking_organization(session: Session, tracking_number: str) -> Optional[uuid.UUID]:
    """Organization owning a tracking number, without exposing any other row.

    PostgreSQL: the ``courier_tracking_organization`` SECURITY DEFINER function,
    which returns only the organization id for a non-draft shipment.
    """
    if _is_postgres(session):
        value = session.execute(text("SELECT courier_tracking_organization(:n)"), {"n": tracking_number}).scalar()
        return uuid.UUID(str(value)) if value else None
    from .operations import Shipment
    from sqlalchemy import select
    row = session.execute(select(Shipment.organization_id).where(
        Shipment.tracking_number == tracking_number, Shipment.status != "draft")).first()
    return row[0] if row else None


def tracking_number_exists(session: Session, tracking_number: str) -> bool:
    """Global (cross-tenant) uniqueness pre-check for new tracking numbers; returns only a boolean."""
    if _is_postgres(session):
        return bool(session.execute(text("SELECT courier_tracking_number_exists(:n)"), {"n": tracking_number}).scalar())
    from .operations import Shipment
    from sqlalchemy import select
    return session.execute(select(Shipment.id).where(Shipment.tracking_number == tracking_number)).first() is not None


@dataclass(frozen=True)
class RoleReport:
    role: str
    superuser: bool
    bypass_rls: bool
    owns_tenant_tables: bool
    rls_tables: int
    rls_tables_expected: int

    @property
    def enforced(self) -> bool:
        return (not self.superuser and not self.bypass_rls and not self.owns_tenant_tables
                and self.rls_tables >= self.rls_tables_expected)


def runtime_role_report(engine: Engine) -> Optional[RoleReport]:
    """Describe whether RLS actually applies to the connected role (PostgreSQL only)."""
    if engine.dialect.name != "postgresql":
        return None
    expected = list(RLS_TENANT_TABLES) + list(RLS_CHILD_TABLES) + list(RLS_PLATFORM_TABLES)
    with engine.connect() as conn:
        role, superuser, bypass = conn.execute(text(
            "SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")).one()
        owns = bool(conn.execute(text(
            "SELECT count(*) FROM pg_tables WHERE schemaname = 'public' AND tableowner = current_user "
            "AND tablename = ANY(:t)"), {"t": expected}).scalar())
        enabled = int(conn.execute(text(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relrowsecurity AND c.relname = ANY(:t)"), {"t": expected}).scalar())
    return RoleReport(str(role), bool(superuser), bool(bypass), owns, enabled, len(expected))
