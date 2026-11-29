"""Platform administration (Phase 15). Strictly separated from tenant business data.

* Platform operators (``users.is_platform_admin``, set only via scripts/platform_admin.py)
  see organization METADATA and AGGREGATES: status, plan, subscription state, usage
  counters, member counts, recent security-relevant audit events. These come from the
  ``courier_platform_org_summary()`` SECURITY DEFINER function, not from tenant tables.
* Business content (shipments, customers, invoices) is reachable ONLY through the
  support-access workflow: an owner/admin of the organization creates a time-limited
  grant; while it is active, a platform operator can read a minimal shipment list.
  Every support read is audit-logged in the organization's audit trail.
* Operators can suspend/reactivate organizations and subscriptions (audited). They can
  never write tenant business data.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text

from ..api.framework import Ctx, iso, page_params, paged, utcnow
from ..core.observability import METRICS
from ..db.identity import AuditEvent, Organization, OrganizationMembership
from ..db.operations import Shipment
from ..db.tenancy import tenant_scope
from ..errors import ApiError
from . import commercial

SECURITY_ACTIONS = ("auth.login_failed", "auth.refresh_reuse_detected", "organization.status_changed",
                    "support_access.granted", "support_access.used", "api_key.created", "api_key.revoked",
                    "organization.account_closure_requested", "subscription.provider_event")


class SubscriptionStatusIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str = Field(pattern="^(active|past_due|suspended|cancelled)$")


def _require(ctx: Ctx) -> None:
    if ctx.user is None or not ctx.user.is_platform_admin:
        raise ApiError(403, "forbidden", "Platform administrator access required")


def overview(ctx: Ctx) -> dict[str, Any]:
    _require(ctx)
    limit, offset = page_params(ctx, 50, 200)
    orgs = ctx.db.scalars(select(Organization).order_by(Organization.created_at).limit(limit).offset(offset)).all()
    total = int(ctx.db.scalar(select(func.count()).select_from(Organization)) or 0)
    members = dict(ctx.db.execute(select(OrganizationMembership.organization_id, func.count())
                                  .where(OrganizationMembership.status == "active")
                                  .group_by(OrganizationMembership.organization_id)).all())
    summary: dict[Any, dict] = {}
    if ctx.db.get_bind().dialect.name == "postgresql":
        for row in ctx.db.execute(text("SELECT * FROM courier_platform_org_summary()")).mappings():
            summary[row["organization_id"]] = dict(row)
    else:   # SQLite tests: same aggregates computed per organization
        for o in orgs:
            with tenant_scope(ctx.db, o.id):
                ent = commercial.entitlements_for(ctx.db, o.id)
                month = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
                summary[o.id] = {"plan_code": ent.plan_code, "subscription_status": ent.status,
                                 "trial_ends_at": ent.trial_ends_at,
                                 "shipments_this_month": commercial.usage_total(ctx.db, o.id, "shipments", month),
                                 "api_requests_this_month": commercial.usage_total(ctx.db, o.id, "api_requests", month),
                                 "ai_requests_this_month": commercial.usage_total(ctx.db, o.id, "ai_requests", month)}
    items = []
    for o in orgs:
        s = summary.get(o.id, {})
        items.append({"id": str(o.id), "name": o.name, "slug": o.slug, "status": o.status,
                      "created_at": iso(o.created_at), "active_members": int(members.get(o.id, 0)),
                      "plan": s.get("plan_code"), "subscription_status": s.get("subscription_status"),
                      "trial_ends_at": iso(s.get("trial_ends_at")),
                      "usage_this_month": {k: int(s.get(f"{k}_this_month") or 0) for k in ("shipments", "api_requests", "ai_requests")},
                      "active_api_keys": int(s.get("active_api_keys") or 0),
                      "active_webhooks": int(s.get("active_webhooks") or 0)})
    return paged(items, total, limit, offset)


def security_events(ctx: Ctx) -> dict[str, Any]:
    _require(ctx)
    limit, offset = page_params(ctx, 50, 200)
    stmt = select(AuditEvent).where(AuditEvent.action.in_(SECURITY_ACTIONS))
    rows = ctx.db.scalars(stmt.order_by(AuditEvent.created_at.desc()).limit(limit).offset(offset)).all()
    total = int(ctx.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    return paged([{"id": str(e.id), "action": e.action, "organization_id": str(e.organization_id) if e.organization_id else None,
                   "created_at": iso(e.created_at), "target_type": e.target_type} for e in rows], total, limit, offset)


def set_subscription_status(ctx: Ctx) -> dict[str, Any]:
    _require(ctx)
    req = ctx.body(SubscriptionStatusIn)
    org_id = ctx.path_uuid("org_id")
    if ctx.db.get(Organization, org_id) is None:
        raise ApiError(404, "organization_not_found", "Organization not found")
    with tenant_scope(ctx.db, org_id):
        sub = commercial.subscription_for(ctx.db, org_id)
        if sub is None:
            raise ApiError(404, "subscription_not_found", "This organization has no subscription")
        previous, sub.status, sub.updated_at = sub.status, req.status, utcnow()
        if req.status == "past_due" and sub.past_due_since is None:
            sub.past_due_since = utcnow()
        sub.version += 1
    ctx.audit("subscription.status_set_by_platform", organization_id=org_id, target_type="subscription",
              target_id=sub.id, previous=previous, status=req.status)
    return {"organization_id": str(org_id), "status": req.status, "previous": previous}


def support_shipments(ctx: Ctx) -> dict[str, Any]:
    """Read-only, minimal, audited support view - only with an active owner-issued grant."""
    _require(ctx)
    org_id = ctx.path_uuid("org_id")
    with tenant_scope(ctx.db, org_id):
        grant = commercial.active_support_grant(ctx.db, org_id)
        if grant is None:
            raise ApiError(403, "support_access_required",
                           "The organization has not granted support access (or the grant expired)")
        limit, offset = page_params(ctx)
        stmt = select(Shipment).where(Shipment.organization_id == org_id)
        rows = ctx.db.scalars(stmt.order_by(Shipment.created_at.desc()).limit(limit).offset(offset)).all()
        total = int(ctx.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
        items = [{"id": str(s.id), "tracking_number": s.tracking_number, "status": s.status,
                  "created_at": iso(s.created_at)} for s in rows]
    ctx.audit("support_access.used", organization_id=org_id, target_type="support_access_grant", target_id=grant.id,
              resource="shipments", rows=len(items))
    return {**paged(items, total, limit, offset), "grant": {"id": str(grant.id), "expires_at": iso(grant.expires_at),
                                                            "reason": grant.reason}}


def metrics(ctx: Ctx) -> dict[str, Any]:
    """In-process request metrics + queue health (no tenant data) for platform operators."""
    _require(ctx)
    from .jobs import queue_health
    return {"http": METRICS.snapshot(), "queue": queue_health(ctx.services.sessions)}
