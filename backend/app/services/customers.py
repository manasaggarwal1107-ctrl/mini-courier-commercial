"""Staff-side customer management and portal invitations (Phase 08)."""
from __future__ import annotations

import secrets
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import or_, select

from ..api.framework import Ctx, Result, iso, page_params, paged, utcnow
from ..core.security import hash_token, new_opaque_token
from ..db.customers import BackgroundJob, Customer, CustomerAccount, CustomerInvitation
from ..db.identity import User
from ..errors import ApiError
from ..repositories.tenant import TenantRepository
from ..schemas.customers import CustomerIn, CustomerInvite, CustomerUpdate
from .email import OutboundEmail, delivery_result

INVITATION_TTL = timedelta(days=7)


def _repo(ctx: Ctx) -> TenantRepository:
    return TenantRepository(ctx.db, ctx.org_id)


def customer_dict(c: Customer) -> dict[str, Any]:
    return {"id": str(c.id), "customer_code": c.customer_code, "name": c.name, "customer_type": c.customer_type,
            "email": c.email, "phone": c.phone, "tax_id": c.tax_id, "billing_line1": c.billing_line1,
            "billing_line2": c.billing_line2, "billing_city": c.billing_city, "billing_region": c.billing_region,
            "billing_postal_code": c.billing_postal_code, "billing_country_code": c.billing_country_code,
            "currency": c.currency, "payment_terms_days": c.payment_terms_days, "status": c.status,
            "notes": c.notes, "version": c.version, "created_at": iso(c.created_at), "updated_at": iso(c.updated_at)}


def require_customer(repo: TenantRepository, customer_id: uuid.UUID) -> Customer:
    return repo.require(Customer, customer_id, "customer")


def _new_code(ctx: Ctx) -> str:
    for _ in range(10):
        code = f"CUS-{secrets.token_hex(3).upper()}"
        if ctx.db.scalar(select(Customer.id).where(Customer.organization_id == ctx.org_id,
                                                   Customer.customer_code == code)) is None:
            return code
    raise ApiError(503, "code_exhausted", "Could not allocate a customer code; retry")


def list_customers(ctx: Ctx) -> dict[str, Any]:
    limit, offset = page_params(ctx)
    repo = _repo(ctx)
    stmt = repo.select(Customer)
    if ctx.query.get("status"):
        stmt = stmt.where(Customer.status == ctx.query["status"])
    if ctx.query.get("q"):
        term = ctx.query["q"].strip()[:100].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{term}%"
        stmt = stmt.where(or_(Customer.name.ilike(like, escape="\\"), Customer.customer_code.ilike(like, escape="\\"),
                              Customer.email.ilike(like, escape="\\")))
    total = repo.count(stmt)
    rows = ctx.db.scalars(stmt.order_by(Customer.name, Customer.id).limit(limit).offset(offset)).all()
    return paged([customer_dict(c) for c in rows], total, limit, offset)


def create_customer(ctx: Ctx) -> Result:
    req = ctx.body(CustomerIn)
    repo = _repo(ctx)
    code = req.customer_code or _new_code(ctx)
    if ctx.db.scalar(repo.select(Customer, Customer.customer_code == code)) is not None:
        raise ApiError(409, "customer_code_taken", "This customer code is already used")
    defaults = (ctx.organization.settings or {}) if ctx.organization else {}
    data = req.model_dump(exclude={"customer_code", "currency"})
    customer = repo.add(Customer(id=uuid.uuid4(), customer_code=code,
                                 currency=req.currency or defaults.get("default_currency", "INR"), **data))
    ctx.db.flush()
    ctx.audit("customer.created", target_type="customer", target_id=customer.id)
    return Result(customer_dict(customer), 201)


def get_customer(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    c = require_customer(repo, ctx.path_uuid("customer_id"))
    accounts = ctx.db.execute(select(CustomerAccount, User.email, User.full_name).join(User, User.id == CustomerAccount.user_id)
                              .where(CustomerAccount.organization_id == ctx.org_id,
                                     CustomerAccount.customer_id == c.id)).all()
    invitations = ctx.db.scalars(repo.select(CustomerInvitation, CustomerInvitation.customer_id == c.id,
                                             CustomerInvitation.accepted_at.is_(None),
                                             CustomerInvitation.revoked_at.is_(None))).all()
    return {**customer_dict(c),
            "portal_accounts": [{"id": str(a.id), "email": email, "full_name": name, "role": a.role,
                                 "status": a.status, "created_at": iso(a.created_at)} for a, email, name in accounts],
            "pending_invitations": [{"id": str(i.id), "email": i.email, "role": i.role,
                                     "expires_at": iso(i.expires_at)} for i in invitations]}


def update_customer(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(CustomerUpdate)
    repo = _repo(ctx)
    c = repo.require(Customer, ctx.path_uuid("customer_id"), "customer", lock=True)
    if c.version != req.version:
        raise ApiError(409, "stale_version", "This customer was changed by someone else. Reload and try again.")
    fields = req.model_dump(exclude_unset=True, exclude={"version"})
    if "customer_code" in fields and fields["customer_code"] and fields["customer_code"] != c.customer_code:
        if ctx.db.scalar(repo.select(Customer, Customer.customer_code == fields["customer_code"])) is not None:
            raise ApiError(409, "customer_code_taken", "This customer code is already used")
    for key, value in fields.items():
        if value is None and key in {"name", "customer_type", "payment_terms_days", "status", "customer_code",
                                     "currency"}:
            continue
        setattr(c, key, value)
    c.version += 1
    ctx.audit("customer.updated", target_type="customer", target_id=c.id, fields=sorted(fields))
    return customer_dict(c)


def invite_portal_user(ctx: Ctx) -> Result:
    ctx.rate_limit(f"customer-invite:org:{ctx.org_id}", 100, 3600)
    from .commercial import require_feature
    require_feature(ctx, "customer_portal")
    req = ctx.body(CustomerInvite)
    repo = _repo(ctx)
    c = require_customer(repo, ctx.path_uuid("customer_id"))
    if c.status != "active":
        raise ApiError(409, "customer_inactive", "Only active customers can be invited to the portal")
    existing = ctx.db.scalar(select(CustomerAccount).join(User, User.id == CustomerAccount.user_id).where(
        CustomerAccount.organization_id == ctx.org_id, User.email == req.email, CustomerAccount.status == "active"))
    if existing is not None:
        raise ApiError(409, "already_customer_user", "This email already has portal access in this organization")
    now = utcnow()
    for old in ctx.db.scalars(repo.select(CustomerInvitation, CustomerInvitation.email == req.email,
                                          CustomerInvitation.accepted_at.is_(None),
                                          CustomerInvitation.revoked_at.is_(None))):
        old.revoked_at = now
    token = new_opaque_token()
    inv = repo.add(CustomerInvitation(customer_id=c.id, email=req.email, role=req.role, token_hash=hash_token(token),
                                      invited_by_user_id=ctx.user_id, expires_at=now + INVITATION_TTL))
    ctx.db.flush()
    accept_path = f"/#/portal-invite?token={token}"
    base = (ctx.services.settings.public_base_url or "").rstrip("/")
    mailer = ctx.services.mailer
    delivered = mailer.deliver(OutboundEmail(
        to=req.email, subject=f"Track your shipments with {ctx.organization.name}",  # type: ignore[union-attr]
        body=f"{ctx.organization.name} invited you to its customer portal for {c.name}.\n\n"  # type: ignore[union-attr]
             f"Accept: {base}{accept_path}\n\nThe invitation expires in 7 days.")) if mailer.configured else False
    ctx.audit("customer.invitation_created", target_type="customer", target_id=c.id, email=req.email, role=req.role)
    body = {"invitation": {"id": str(inv.id), "email": inv.email, "role": inv.role, "expires_at": iso(inv.expires_at)},
            "email_delivery": delivery_result(mailer, delivered)}
    if not mailer.configured:            # no mail transport (never in production): share the one-time link manually
        body["accept_path"] = accept_path
    return Result(body, 201)


def revoke_portal_account(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    c = require_customer(repo, ctx.path_uuid("customer_id"))
    account = ctx.db.scalar(repo.select(CustomerAccount, CustomerAccount.id == ctx.path_uuid("account_id"),
                                        CustomerAccount.customer_id == c.id))
    if account is None:
        raise ApiError(404, "account_not_found", "Portal account not found")
    account.status, account.revoked_at = "revoked", utcnow()
    ctx.audit("customer.portal_access_revoked", target_type="customer_account", target_id=account.id)
    return {"ok": True}


# ------------------------------------------------------------- notifications
def enqueue_status_notification(ctx: Ctx, shipment, event_id: uuid.UUID) -> None:
    """Queue a status e-mail for opted-in portal users (processed by scripts/run_worker.py)."""
    if shipment.customer_id is None:
        return
    ctx.db.add(BackgroundJob(organization_id=shipment.organization_id, job_type="shipment_status_notification",
                             dedupe_key=str(event_id), payload={"shipment_id": str(shipment.id),
                                                                "status": shipment.status},
                             status="queued", attempts=0, max_attempts=5, run_after=utcnow(), created_at=utcnow()))
