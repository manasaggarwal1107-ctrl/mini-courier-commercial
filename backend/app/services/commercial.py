"""SaaS commercialization (Phase 15): plans, subscriptions, entitlements, usage metering, billing readiness.

Principles
----------
* **Server-side entitlements.** Every gated capability calls :func:`require_feature` or
  :func:`check_limit` here; hiding a button in the UI is cosmetic only.
* **History is never held hostage.** Reads (GET) are never blocked by subscription state;
  a suspended, cancelled or expired organization keeps read access, data export and
  billing/subscription management. Only *new work* (writes) is restricted.
* **Idempotent metering.** ``usage_records`` rows of kind ``event`` are unique per
  (organization, metric, dedupe_key); a retried request with the same idempotency key or
  the same resource id never counts twice.
* **No live payments.** :class:`SandboxBillingProvider` is a clearly labelled simulation.
  A real provider needs owner approval, sandbox credentials and a reviewed adapter;
  provider webhooks are verified (HMAC + replay window) and applied idempotently.
* Plan prices are concepts (``price_status='draft'``) until the owner approves them.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from ..api.framework import Ctx, Result, aware, iso, utcnow
from ..core.permissions import Permission as P
from ..db.platform import BillingEvent, OrganizationRequest, Plan, Subscription, SupportAccessGrant, UsageRecord
from ..db.tenancy import bind_tenant
from ..errors import ApiError
from ..payments import verify_webhook_signature
from ..repositories.tenant import TenantRepository

TRIAL_DAYS = int(os.getenv("COURIER_TRIAL_DAYS", "14"))
GRACE_DAYS = int(os.getenv("COURIER_PAST_DUE_GRACE_DAYS", "14"))
FEATURES = ("analytics", "customer_portal", "advanced_routing", "api_access", "webhooks", "ai_insights")
LIMIT_METRICS = {"shipments_per_month": "shipments", "api_requests_per_day": "api_requests",
                 "ai_requests_per_month": "ai_requests"}
WARN_AT = 0.8


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanChange(Strict):
    plan_code: str = Field(min_length=2, max_length=32)
    billing_interval: str = Field(default="month", pattern="^(month|year)$")


class SupportGrantIn(Strict):
    reason: str = Field(min_length=5, max_length=300)
    hours: int = Field(default=24, ge=1, le=168)


class OrgRequestIn(Strict):
    request_type: str = Field(pattern="^(data_export|account_closure)$")
    reason: Optional[str] = Field(default=None, max_length=500)


# ------------------------------------------------------------ state model
@dataclass(frozen=True)
class Entitlements:
    plan_code: str
    plan_name: str
    status: str                     # stored status
    effective_status: str           # trialing | active | past_due | grace_expired | trial_expired | suspended | cancelled
    writes_allowed: bool
    features: dict[str, bool]
    limits: dict[str, Optional[int]]
    trial_ends_at: Optional[datetime]
    reason: Optional[str]


def _plan(db, code: str) -> Plan:
    plan = db.scalar(select(Plan).where(Plan.code == code))
    if plan is None:
        raise ApiError(404, "plan_not_found", "Unknown plan")
    return plan


def start_trial(db, organization_id: uuid.UUID) -> Subscription:
    """Called in the organization-creation transaction (tenant already bound)."""
    now = utcnow()
    plan = _plan(db, "trial")
    sub = Subscription(organization_id=organization_id, plan_id=plan.id, status="trialing", billing_interval="month",
                       trial_ends_at=now + timedelta(days=TRIAL_DAYS), current_period_start=now,
                       current_period_end=now + timedelta(days=TRIAL_DAYS), provider="none",
                       created_at=now, updated_at=now)
    db.add(sub)
    return sub


def subscription_for(db, organization_id: uuid.UUID) -> Optional[Subscription]:
    return db.scalar(select(Subscription).where(Subscription.organization_id == organization_id))


def entitlements_for(db, organization_id: uuid.UUID, now: Optional[datetime] = None) -> Entitlements:
    now = now or utcnow()
    sub = subscription_for(db, organization_id)
    if sub is not None and sub.status == "active" and aware(sub.current_period_end) <= now:
        sub = _locked_subscription(db, organization_id)        # due: lock, then roll over exactly once
        _roll_over_if_due(db, sub, now)
    if sub is None:
        # Organizations created before Phase 15 (no subscription row): grandfathered, unmetered,
        # writes allowed. Platform operators assign a plan explicitly (owner decision).
        return Entitlements("legacy", "Legacy (unassigned)", "none", "legacy", True, {f: True for f in FEATURES},
                            {}, None, None)
    plan = db.get(Plan, sub.plan_id)
    assert plan is not None
    status, effective, reason = sub.status, sub.status, None
    if status == "trialing" and sub.trial_ends_at and aware(sub.trial_ends_at) <= now:
        effective, reason = "trial_expired", "The trial has ended. Choose a plan to continue creating new work."
    elif status == "past_due":
        since = aware(sub.past_due_since) or now
        if now - since > timedelta(days=GRACE_DAYS):
            effective, reason = "grace_expired", "Payment is overdue beyond the grace period."
        else:
            reason = f"Payment is overdue; new work stays enabled until {iso(since + timedelta(days=GRACE_DAYS))}."
    elif status == "suspended":
        reason = "This subscription is suspended."
    elif status == "cancelled":
        reason = "This subscription is cancelled."
    writes = effective in {"trialing", "active", "past_due"}
    features = {f: bool((plan.features or {}).get(f, False)) for f in FEATURES}
    limits = {k: v for k, v in (plan.limits or {}).items()}
    return Entitlements(plan.code, plan.name, status, effective, writes, features, limits,
                        aware(sub.trial_ends_at), reason)


# --------------------------------------------------------- enforcement API
def require_writes(ctx: Ctx) -> Entitlements:
    ent = entitlements_for(ctx.db, ctx.org_id)
    if not ent.writes_allowed:
        raise ApiError(402, "subscription_inactive", ent.reason or "The subscription does not allow new work",
                       {"effective_status": ent.effective_status, "read_access": True})
    return ent


def require_feature(ctx: Ctx, feature: str) -> Entitlements:
    ent = require_writes(ctx) if ctx.method != "GET" else entitlements_for(ctx.db, ctx.org_id)
    if not ent.features.get(feature, False):
        raise ApiError(402, "feature_not_in_plan", f"Your plan ({ent.plan_name}) does not include {feature.replace('_', ' ')}",
                       {"feature": feature, "plan": ent.plan_code})
    return ent


def _period_start(metric_limit: str, now: datetime) -> datetime:
    if metric_limit.endswith("_per_day"):
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def usage_total(db, organization_id: uuid.UUID, metric: str, since: datetime) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(UsageRecord.quantity), 0)).where(
        UsageRecord.organization_id == organization_id, UsageRecord.metric == metric,
        UsageRecord.occurred_on >= since)) or 0)


def count_resource(db, organization_id: uuid.UUID, limit_name: str) -> int:
    from ..db.identity import OrganizationMembership
    from ..db.operations import Courier, Vehicle
    if limit_name == "users":
        return int(db.scalar(select(func.count()).select_from(OrganizationMembership).where(
            OrganizationMembership.organization_id == organization_id, OrganizationMembership.status == "active")) or 0)
    model = {"couriers": Courier, "vehicles": Vehicle}[limit_name]
    return int(db.scalar(select(func.count()).select_from(model).where(model.organization_id == organization_id)) or 0)


def check_limit(ctx: Ctx, limit_name: str, adding: int = 1) -> None:
    """Refuse an operation that would exceed the plan limit (402 ``plan_limit_reached``)."""
    ent = require_writes(ctx)
    limit = ent.limits.get(limit_name)
    if limit is None:
        return
    now = utcnow()
    if limit_name in LIMIT_METRICS:
        used = usage_total(ctx.db, ctx.org_id, LIMIT_METRICS[limit_name], _period_start(limit_name, now))
    else:
        used = count_resource(ctx.db, ctx.org_id, limit_name)
    if used + adding > limit:
        raise ApiError(402, "plan_limit_reached", f"Your plan allows {limit} {limit_name.replace('_', ' ')}; "
                       f"{used} already used.", {"limit": limit_name, "allowed": limit, "used": used})


def record_usage(db, organization_id: uuid.UUID, metric: str, dedupe_key: str, quantity: int = 1,
                 *, counter: bool = False) -> None:
    """Idempotent metering. Event rows: one per dedupe key. Counter rows: one per key, incremented."""
    now = utcnow()
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    stmt = insert(UsageRecord).values(id=uuid.uuid4(), organization_id=organization_id, metric=metric,
                                      kind="counter" if counter else "event", dedupe_key=dedupe_key[:120],
                                      quantity=quantity, occurred_on=now)
    if counter:
        stmt = stmt.on_conflict_do_update(index_elements=["organization_id", "metric", "dedupe_key"],
                                          set_={"quantity": UsageRecord.quantity + quantity})
    else:
        stmt = stmt.on_conflict_do_nothing(index_elements=["organization_id", "metric", "dedupe_key"])
    db.execute(stmt)


# -------------------------------------------------------------- endpoints
def _plan_dict(p: Plan) -> dict[str, Any]:
    return {"code": p.code, "name": p.name, "monthly_price_minor": p.monthly_price_minor,
            "annual_price_minor": p.annual_price_minor, "currency": p.currency, "price_status": p.price_status,
            "price_note": None if p.price_status == "approved" else "Indicative plan concept - prices not yet approved",
            "limits": p.limits, "features": p.features, "support_level": p.support_level}


def list_plans(ctx: Ctx) -> dict[str, Any]:
    rows = ctx.db.scalars(select(Plan).where(Plan.public.is_(True)).order_by(Plan.sort_order)).all()
    return {"items": [_plan_dict(p) for p in rows]}


def subscription_view(ctx: Ctx) -> dict[str, Any]:
    ent = entitlements_for(ctx.db, ctx.org_id)
    sub = subscription_for(ctx.db, ctx.org_id)
    now = utcnow()
    usage = []
    for limit_name, allowed in ent.limits.items():
        if limit_name in LIMIT_METRICS:
            used = usage_total(ctx.db, ctx.org_id, LIMIT_METRICS[limit_name], _period_start(limit_name, now))
        elif limit_name in {"users", "couriers", "vehicles"}:
            used = count_resource(ctx.db, ctx.org_id, limit_name)
        else:
            continue
        ratio = (used / allowed) if allowed else None
        usage.append({"limit": limit_name, "used": used, "allowed": allowed,
                      "warning": bool(allowed is not None and allowed > 0 and ratio is not None and ratio >= WARN_AT),
                      "exceeded": bool(allowed is not None and used >= allowed)})
    pending = ctx.db.get(Plan, sub.pending_plan_id) if sub and sub.pending_plan_id else None
    return {"plan": {"code": ent.plan_code, "name": ent.plan_name}, "status": ent.status,
            "effective_status": ent.effective_status, "writes_allowed": ent.writes_allowed, "reason": ent.reason,
            "trial_ends_at": iso(ent.trial_ends_at), "features": ent.features, "usage": usage,
            "billing_interval": sub.billing_interval if sub else None,
            "current_period_end": iso(sub.current_period_end) if sub else None,
            "cancel_at_period_end": bool(sub and sub.cancel_at_period_end),
            "pending_plan": pending.code if pending else None,
            "payment_provider": sub.provider if sub else "none",
            "payment_note": "No live payment gateway is configured; plan changes are recorded without charging."}


RESOURCE_LIMITS = ("users", "couriers", "vehicles")
NEEDS_PROVIDER = ("past_due", "suspended")


def _locked_subscription(db, organization_id: uuid.UUID) -> Optional[Subscription]:
    """Row-locked subscription: concurrent plan changes and rollovers are serialised (PostgreSQL)."""
    return db.scalar(select(Subscription).where(Subscription.organization_id == organization_id)
                     .with_for_update(of=Subscription))


def exceeded_limits(db, organization_id: uuid.UUID, plan: Plan) -> list[dict[str, Any]]:
    """Existing records that would exceed ``plan``'s resource limits. Nothing is ever deleted to fit."""
    out = []
    for name in RESOURCE_LIMITS:
        allowed = (plan.limits or {}).get(name)
        if allowed is not None:
            used = count_resource(db, organization_id, name)
            if used > allowed:
                out.append({"limit": name, "allowed": allowed, "current": used, "reduce_by": used - allowed})
    return out


def _period_warnings(db, organization_id: uuid.UUID, plan: Plan) -> list[str]:
    now = utcnow()
    notes = []
    for limit_name, metric in LIMIT_METRICS.items():
        allowed = (plan.limits or {}).get(limit_name)
        if allowed is not None:
            used = usage_total(db, organization_id, metric, _period_start(limit_name, now))
            if used >= allowed:
                notes.append(f"{limit_name}: {used} already used of {allowed}; new usage is blocked until the period resets "
                             "(existing records are unaffected)")
    return notes


def _audit_system(db, organization_id: uuid.UUID, action: str, sub: Subscription, **details: Any) -> None:
    from ..db.identity import AuditEvent
    db.add(AuditEvent(organization_id=organization_id, actor_user_id=None, action=action, target_type="subscription",
                      target_id=str(sub.id), details={k: v for k, v in details.items() if v is not None},
                      created_at=utcnow()))


def change_plan(ctx: Ctx) -> dict[str, Any]:
    """Change plan without ever deleting data.

    * A change to a plan whose user/courier/vehicle limits are BELOW the organization's current
      records is refused (409 ``downgrade_exceeds_limits``, listing every limit and how much to
      reduce). The owner reduces records deliberately (deactivate couriers, revoke members ...)
      and retries; nothing is removed automatically.
    * Active subscriptions: upgrades apply now; downgrades are scheduled for the period end and
      re-checked then. Trial/cancelled subscriptions apply the (checked) plan now.
    * ``past_due`` / ``suspended`` subscriptions cannot reactivate themselves by choosing a
      plan; that needs a payment-provider event or a platform operator.
    * The subscription row is locked, so concurrent requests are applied one after another.
    """
    req = ctx.body(PlanChange)
    plan = _plan(ctx.db, req.plan_code)
    if not plan.public:
        raise ApiError(422, "plan_not_selectable", "This plan cannot be selected")
    sub = _locked_subscription(ctx.db, ctx.org_id)
    now = utcnow()
    if sub is None:
        sub = start_trial(ctx.db, ctx.org_id)
        ctx.db.flush()
    _roll_over_if_due(ctx.db, sub, now)
    if sub.status in NEEDS_PROVIDER:
        raise ApiError(409, "subscription_requires_payment",
                       f"The subscription is {sub.status.replace('_', ' ')}; it is reactivated by settling payment, "
                       "not by changing plan", {"status": sub.status})
    exceeded = exceeded_limits(ctx.db, ctx.org_id, plan)
    if exceeded:
        raise ApiError(409, "downgrade_exceeds_limits",
                       "Your current records exceed the limits of this plan. Reduce them first; nothing is deleted "
                       "automatically.", {"plan": plan.code, "exceeded": exceeded})
    current = ctx.db.get(Plan, sub.plan_id)
    scheduled = sub.status == "active" and current is not None and plan.sort_order < current.sort_order
    if scheduled:
        sub.pending_plan_id = plan.id
        result = "scheduled_at_period_end"
    else:
        sub.plan_id, sub.pending_plan_id = plan.id, None
        sub.status, sub.billing_interval = "active", req.billing_interval
        sub.trial_ends_at, sub.past_due_since, sub.cancel_at_period_end = None, None, False
        sub.current_period_start = now
        sub.current_period_end = now + (timedelta(days=365) if req.billing_interval == "year" else timedelta(days=30))
        result = "applied"
    sub.version += 1
    sub.updated_at = now
    warnings = _period_warnings(ctx.db, ctx.org_id, plan)
    ctx.audit("subscription.plan_changed", target_type="subscription", target_id=sub.id, plan=plan.code,
              previous=current.code if current else None, result=result, version=sub.version)
    return {"result": result, "warnings": warnings, "subscription": subscription_view(ctx)}


def cancel_subscription(ctx: Ctx) -> dict[str, Any]:
    sub = _locked_subscription(ctx.db, ctx.org_id)
    if sub is None:
        raise ApiError(404, "subscription_not_found", "There is no subscription to cancel")
    sub.cancel_at_period_end, sub.updated_at = True, utcnow()
    sub.version += 1
    ctx.audit("subscription.cancel_requested", target_type="subscription", target_id=sub.id,
              note="takes effect at period end; data stays readable and exportable")
    return subscription_view(ctx)


def apply_period_rollover(db, sub: Subscription, now: Optional[datetime] = None) -> str:
    """Period-end processing: cancellation, pending downgrade (re-checked), renewal. Never deletes data."""
    now = now or utcnow()
    if aware(sub.current_period_end) > now or sub.status not in {"active", "trialing"}:
        return "not_due"
    if sub.status == "trialing":
        return "not_due"                    # trial expiry is evaluated by entitlements_for
    if sub.cancel_at_period_end:
        sub.status = "cancelled"
        sub.version += 1
        _audit_system(db, sub.organization_id, "subscription.cancelled_at_period_end", sub)
        return "cancelled"
    outcome = "renewed"
    if sub.pending_plan_id:
        target = db.get(Plan, sub.pending_plan_id)
        exceeded = exceeded_limits(db, sub.organization_id, target) if target else []
        if target is None or exceeded:
            outcome = "downgrade_blocked"   # keep the current plan; the owner must reduce records first
            _audit_system(db, sub.organization_id, "subscription.downgrade_blocked", sub,
                          plan=target.code if target else None, exceeded=exceeded)
        else:
            sub.plan_id, sub.pending_plan_id = sub.pending_plan_id, None
            _audit_system(db, sub.organization_id, "subscription.downgraded", sub, plan=target.code)
    sub.current_period_start = now
    sub.current_period_end = now + (timedelta(days=365) if sub.billing_interval == "year" else timedelta(days=30))
    sub.version += 1
    return outcome


def _roll_over_if_due(db, sub: Optional[Subscription], now: Optional[datetime] = None) -> None:
    """Period rollover is evaluated lazily whenever the subscription is read for entitlements
    (there is no scheduler); catching up several missed periods is a loop of renewals."""
    now = now or utcnow()
    for _ in range(36):
        if sub is None or apply_period_rollover(db, sub, now) in {"not_due", "cancelled"}:
            return


# ----------------------------------------------------- support & requests
def grant_support_access(ctx: Ctx) -> Result:
    req = ctx.body(SupportGrantIn)
    now = utcnow()
    grant = TenantRepository(ctx.db, ctx.org_id).add(SupportAccessGrant(
        reason=req.reason, granted_by_user_id=ctx.user_id, created_at=now, expires_at=now + timedelta(hours=req.hours)))
    ctx.db.flush()
    ctx.audit("support_access.granted", target_type="support_access_grant", target_id=grant.id, hours=req.hours)
    return Result(_grant_dict(grant), 201)


def list_support_grants(ctx: Ctx) -> dict[str, Any]:
    repo = TenantRepository(ctx.db, ctx.org_id)
    rows = ctx.db.scalars(repo.select(SupportAccessGrant).order_by(SupportAccessGrant.created_at.desc()).limit(50)).all()
    return {"items": [_grant_dict(g) for g in rows]}


def revoke_support_grant(ctx: Ctx) -> dict[str, Any]:
    repo = TenantRepository(ctx.db, ctx.org_id)
    grant = repo.require(SupportAccessGrant, ctx.path_uuid("grant_id"), "support_access_grant")
    grant.revoked_at = grant.revoked_at or utcnow()
    ctx.audit("support_access.revoked", target_type="support_access_grant", target_id=grant.id)
    return _grant_dict(grant)


def _grant_dict(g: SupportAccessGrant) -> dict[str, Any]:
    active = g.revoked_at is None and aware(g.expires_at) > utcnow()
    return {"id": str(g.id), "reason": g.reason, "created_at": iso(g.created_at), "expires_at": iso(g.expires_at),
            "revoked_at": iso(g.revoked_at), "active": active}


def active_support_grant(db, organization_id: uuid.UUID) -> Optional[SupportAccessGrant]:
    return db.scalar(select(SupportAccessGrant).where(
        SupportAccessGrant.organization_id == organization_id, SupportAccessGrant.revoked_at.is_(None),
        SupportAccessGrant.expires_at > utcnow()).order_by(SupportAccessGrant.expires_at.desc()).limit(1))


def create_org_request(ctx: Ctx) -> Result:
    req = ctx.body(OrgRequestIn)
    if req.request_type == "account_closure":
        ctx.require(P.ORGANIZATION_OWNERSHIP)
    row = TenantRepository(ctx.db, ctx.org_id).add(OrganizationRequest(
        request_type=req.request_type, reason=req.reason, requested_by_user_id=ctx.user_id, created_at=utcnow()))
    ctx.db.flush()
    ctx.audit(f"organization.{req.request_type}_requested", target_type="organization_request", target_id=row.id)
    return Result({"id": str(row.id), "request_type": row.request_type, "status": row.status,
                   "created_at": iso(row.created_at),
                   "note": "Recorded for processing by the operator. Nothing has been deleted."}, 201)


def list_org_requests(ctx: Ctx) -> dict[str, Any]:
    repo = TenantRepository(ctx.db, ctx.org_id)
    rows = ctx.db.scalars(repo.select(OrganizationRequest).order_by(OrganizationRequest.created_at.desc())).all()
    return {"items": [{"id": str(r.id), "request_type": r.request_type, "status": r.status, "reason": r.reason,
                       "created_at": iso(r.created_at)} for r in rows]}


def export_organization_data(ctx: Ctx) -> Result:
    """Machine-readable export of the organization's core business records (owner/admin, audited)."""
    from ..db.customers import Customer
    from ..db.finance import Invoice
    from ..db.operations import Courier, Shipment, Vehicle
    repo = TenantRepository(ctx.db, ctx.org_id)
    ctx.rate_limit(f"org-export:{ctx.org_id}", 5, 3600)
    cap = 50_000
    data = {
        "organization": {"id": str(ctx.org_id), "name": ctx.organization.name if ctx.organization else None},
        "exported_at": iso(utcnow()), "format_version": 1,
        "shipments": [{"id": str(s.id), "tracking_number": s.tracking_number, "reference": s.reference,
                       "status": s.status, "service_type": s.service_type, "created_at": iso(s.created_at),
                       "delivered_at": iso(s.delivered_at)}
                      for s in ctx.db.scalars(repo.select(Shipment).order_by(Shipment.created_at).limit(cap))],
        "customers": [{"id": str(c.id), "name": c.name, "status": c.status}
                      for c in ctx.db.scalars(repo.select(Customer).limit(cap))],
        "couriers": [{"id": str(c.id), "name": c.full_name, "status": c.employment_status}
                     for c in ctx.db.scalars(repo.select(Courier).limit(cap))],
        "vehicles": [{"id": str(v.id), "registration_number": v.registration_number, "status": v.status}
                     for v in ctx.db.scalars(repo.select(Vehicle).limit(cap))],
        "invoices": [{"id": str(i.id), "number": i.number, "status": i.status, "currency": i.currency,
                      "total_minor": i.total_minor, "balance_minor": i.balance_minor}
                     for i in ctx.db.scalars(repo.select(Invoice).limit(cap))],
    }
    ctx.audit("organization.data_exported", target_type="organization", target_id=ctx.org_id,
              shipments=len(data["shipments"]))
    return Result("application/json", raw=json.dumps(data, indent=1).encode(),
                  headers={"Content-Disposition": 'attachment; filename="organization-export.json"'})


# --------------------------------------------------- billing provider abstraction
class SandboxBillingProvider:
    """SIMULATION ONLY. Signs and verifies events exactly like a real provider integration would,
    so the webhook path is testable end to end. It never moves money."""
    name = "sandbox"

    def __init__(self, secret: str) -> None:
        self.secret = secret

    def sign(self, payload: bytes, timestamp: Optional[int] = None) -> tuple[str, str]:
        ts = str(int(time.time()) if timestamp is None else timestamp)
        sig = hmac.new(self.secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
        return ts, sig


def billing_secret(provider: str) -> Optional[str]:
    if provider != "sandbox":
        return None
    secret = os.getenv("COURIER_BILLING_SANDBOX_SECRET") or ""
    return secret if len(secret) >= 32 else None


EVENT_STATUS = {"subscription.activated": "active", "invoice.payment_failed": "past_due",
                "subscription.suspended": "suspended", "subscription.cancelled": "cancelled",
                "invoice.paid": "active"}


def billing_webhook(ctx: Ctx) -> Result:
    """Provider -> us. Verified BEFORE parsing; applied once per (provider, event id)."""
    provider = str(ctx.path_params.get("provider", ""))
    secret = billing_secret(provider)
    if secret is None or ctx.services.settings.environment == "production" and provider == "sandbox":
        raise ApiError(404, "billing_provider_not_configured", "No subscription billing provider is configured")
    if not verify_webhook_signature(secret, ctx.raw_bytes, ctx.headers.get("x-billing-signature", ""),
                                    ctx.headers.get("x-billing-timestamp", "")):
        raise ApiError(401, "invalid_signature", "Webhook signature verification failed")
    body = ctx.raw_body if isinstance(ctx.raw_body, dict) else {}
    event_id, event_type = str(body.get("id", ""))[:120], str(body.get("type", ""))[:60]
    try:
        org_id = uuid.UUID(str(body.get("organization_id")))
    except ValueError:
        raise ApiError(422, "invalid_event", "organization_id missing") from None
    if not event_id or event_type not in EVENT_STATUS:
        raise ApiError(422, "invalid_event", "Unsupported or malformed event")
    if ctx.db.scalar(select(BillingEvent).where(BillingEvent.provider == provider, BillingEvent.event_id == event_id)):
        return Result({"ok": True, "duplicate": True})
    bind_tenant(ctx.db, org_id)
    sub = subscription_for(ctx.db, org_id)
    outcome = "ignored_no_subscription"
    if sub is not None:
        new_status = EVENT_STATUS[event_type]
        if new_status == "past_due" and sub.past_due_since is None:
            sub.past_due_since = utcnow()
        if new_status == "active":
            sub.past_due_since = None
        sub.status, sub.updated_at, sub.provider = new_status, utcnow(), provider
        sub.version += 1
        outcome = f"status:{new_status}"
    ctx.db.add(BillingEvent(provider=provider, event_id=event_id, event_type=event_type, organization_id=org_id,
                            received_at=utcnow(), outcome=outcome))
    ctx.audit("subscription.provider_event", organization_id=org_id, target_type="subscription",
              target_id=sub.id if sub else None, event_type=event_type, outcome=outcome)
    return Result({"ok": True, "duplicate": False, "outcome": outcome})
