"""Customer portal API (Phase 08): ``/api/v1/portal/{org_id}/...``.

Authorization boundary:
* The portal context comes ONLY from an active ``customer_accounts`` row for the
  signed-in user in that organization, whose customer is active. Staff
  memberships grant nothing here, and the resolved context carries NO staff
  permissions (``ctx.permissions`` is empty), so staff-only helpers fail closed.
* Every shipment/invoice query is filtered by ``organization_id`` AND the
  caller's ``customer_id``; other customers' records are indistinguishable from
  missing ones (404).
* Customers see their own booking data (addresses, parcels, instructions they
  entered) and privacy-safe tracking (public labels, city level). They never see
  dispatch, courier, vehicle, internal event descriptions or audit data.
"""
from __future__ import annotations

import uuid
from typing import Any, Callable

from sqlalchemy import func, select

from ..api.framework import Ctx, Result, aware, iso, page_params, paged, utcnow
from ..api.idempotency import header_key, run_idempotent
from ..core.security import hash_token
from ..db.customers import Customer, CustomerAccount, CustomerInvitation
from ..db.identity import Organization
from ..db.tenancy import bind_tenant
from ..db.operations import DispatchAssignment, Shipment, ShipmentEvent, ShipmentParcel
from ..db.tracking import DeliveryProof
from ..domain.lifecycle import ShipmentStatus, grams_to_kg, shipment_transition_allowed
from ..errors import ApiError
from ..repositories.tenant import TenantRepository
from ..schemas.customers import PortalAccountUpdate, PortalCancel, PortalShipmentRequest
from ..schemas.identity import TokenRequest
from .public_tracking import PUBLIC_LABELS, _city
from .shipments import _create, address_dict, apply_transition, parcel_dict, record_event

CLOSED = ("delivered", "returned", "cancelled")
CUSTOMER_CANCELLABLE = ("requested",)
CANCEL_REQUESTABLE = ("created", "awaiting_pickup")


# ------------------------------------------------------------------ context
def resolve_portal(ctx: Ctx) -> tuple[CustomerAccount, Customer]:
    try:
        org_id = uuid.UUID(str(ctx.path_params.get("org_id")))
    except ValueError:
        raise ApiError(404, "portal_not_found", "Customer portal not found") from None
    account = ctx.db.scalar(select(CustomerAccount).where(CustomerAccount.organization_id == org_id,
                                                          CustomerAccount.user_id == ctx.user_id,
                                                          CustomerAccount.status == "active"))
    if account is None:
        raise ApiError(404, "portal_not_found", "Customer portal not found")
    bind_tenant(ctx.db, org_id)   # verified customer account -> RLS scope for this transaction
    org = ctx.db.get(Organization, org_id)
    customer = ctx.db.scalar(select(Customer).where(Customer.organization_id == org_id,
                                                    Customer.id == account.customer_id))
    if org is None or org.status != "active" or customer is None or customer.status != "active":
        raise ApiError(403, "portal_unavailable", "Portal access for this account is currently suspended")
    ctx.organization, ctx.membership, ctx.permissions = org, None, frozenset()
    return account, customer


def portal(handler: Callable[[Ctx, CustomerAccount, Customer], Any]) -> Callable[[Ctx], Any]:
    def wrapped(ctx: Ctx) -> Any:
        account, customer = resolve_portal(ctx)
        return handler(ctx, account, customer)
    wrapped.__name__ = handler.__name__
    return wrapped


def _repo(ctx: Ctx) -> TenantRepository:
    return TenantRepository(ctx.db, ctx.org_id)


def _mine(repo: TenantRepository, customer: Customer, *criteria: Any):
    return repo.select(Shipment, Shipment.customer_id == customer.id, *criteria)


def _require_mine(ctx: Ctx, repo: TenantRepository, customer: Customer, *, lock: bool = False) -> Shipment:
    stmt = _mine(repo, customer, Shipment.id == ctx.path_uuid("shipment_id"))
    if lock:
        stmt = stmt.with_for_update(of=Shipment)
    shipment = ctx.db.scalar(stmt)
    if shipment is None:
        raise ApiError(404, "shipment_not_found", "Shipment not found")
    return shipment


# -------------------------------------------------------------- serializers
def _summary(s: Shipment) -> dict[str, Any]:
    return {"id": str(s.id), "tracking_number": s.tracking_number, "reference": s.reference, "status": s.status,
            "status_label": PUBLIC_LABELS.get(s.status, s.status), "service_type": s.service_type,
            "priority": s.priority,
            "recipient": {"contact_name": s.recipient.contact_name, "city": s.recipient.city,
                          "country_code": s.recipient.country_code},
            "created_at": iso(s.created_at), "expected_delivery_at": iso(s.expected_delivery_at),
            "delivered_at": iso(s.delivered_at), "cancellation_requested": s.cancellation_requested_at is not None}


def _events(ctx: Ctx, shipment: Shipment) -> list[dict[str, Any]]:
    rows = ctx.db.scalars(select(ShipmentEvent).where(
        ShipmentEvent.organization_id == shipment.organization_id, ShipmentEvent.shipment_id == shipment.id,
        ShipmentEvent.status_to.is_not(None)).order_by(ShipmentEvent.occurred_at.desc(),
                                                       ShipmentEvent.recorded_at.desc())).all()
    return [{"status": e.status_to, "label": PUBLIC_LABELS.get(e.status_to or "", e.status_to),
             "occurred_at": iso(e.occurred_at), "city": _city(e.status_to or "", shipment)} for e in rows]


def _on_active_dispatch(ctx: Ctx, shipment: Shipment) -> bool:
    return ctx.db.scalar(select(DispatchAssignment.id).where(
        DispatchAssignment.organization_id == shipment.organization_id,
        DispatchAssignment.shipment_id == shipment.id, DispatchAssignment.status == "active")) is not None


def _detail(ctx: Ctx, repo: TenantRepository, s: Shipment) -> dict[str, Any]:
    parcels = ctx.db.scalars(repo.select(ShipmentParcel, ShipmentParcel.shipment_id == s.id)
                             .order_by(ShipmentParcel.sequence)).all()
    proof = ctx.db.scalar(repo.select(DeliveryProof, DeliveryProof.shipment_id == s.id))
    return {**_summary(s), "sender": address_dict(s.sender), "recipient": address_dict(s.recipient),
            "currency": s.currency, "declared_value_minor": s.declared_value_minor,
            "delivery_instructions": s.delivery_instructions, "expected_pickup_at": iso(s.expected_pickup_at),
            "picked_up_at": iso(s.picked_up_at), "cancelled_at": iso(s.cancelled_at),
            "cancellation_reason": s.cancellation_reason,
            "cancellation_request_reason": s.cancellation_request_reason,
            "parcels": [{k: v for k, v in parcel_dict(p).items() if k != "updated_at"} for p in parcels],
            "parcel_count": len(parcels), "total_weight_kg": grams_to_kg(sum(p.weight_g for p in parcels)),
            "events": _events(ctx, s),
            "delivery_confirmation": {"received_by": proof.recipient_name, "delivered_at": iso(proof.delivered_at)}
            if proof else None,
            "can_cancel": s.status in CUSTOMER_CANCELLABLE,
            "can_request_cancellation": s.status in CANCEL_REQUESTABLE and s.cancellation_requested_at is None
            and not _on_active_dispatch(ctx, s)}


# ---------------------------------------------------------------- endpoints
def my_accounts(ctx: Ctx) -> dict[str, Any]:
    from ..repositories.customer_accounts import own_customer_accounts
    rows = own_customer_accounts(ctx.db, ctx.user_id, active_orgs_only=False)
    return {"items": [{"organization": {"id": str(o.id), "name": o.name, "status": o.status},
                       "customer": {"id": str(c.id), "name": c.name, "status": c.status},
                       "role": a.role} for a, c, o in rows]}


def accept_invitation(ctx: Ctx) -> Result:
    ctx.rate_limit(f"portal-invite-accept:user:{ctx.user_id}", 20, 3600)
    token = ctx.body(TokenRequest).token
    inv = ctx.db.scalar(select(CustomerInvitation).where(
        CustomerInvitation.token_hash == hash_token(token)).with_for_update())
    user = ctx.user
    assert user is not None
    invalid = ApiError(400, "invalid_invitation", "This invitation is invalid, expired or for a different email address")
    if inv is None or inv.accepted_at or inv.revoked_at or aware(inv.expires_at) <= utcnow() or inv.email != user.email:
        raise invalid
    if ctx.services.settings.invitations_require_verified_email and user.email_verified_at is None:
        raise ApiError(403, "email_not_verified", "Verify your email address before accepting this invitation")
    bind_tenant(ctx.db, inv.organization_id)
    org = ctx.db.get(Organization, inv.organization_id)
    customer = ctx.db.scalar(select(Customer).where(Customer.organization_id == inv.organization_id,
                                                    Customer.id == inv.customer_id))
    if org is None or org.status != "active" or customer is None or customer.status != "active":
        raise invalid
    account = ctx.db.scalar(select(CustomerAccount).where(CustomerAccount.organization_id == inv.organization_id,
                                                          CustomerAccount.user_id == user.id))
    if account is not None and account.status == "active":
        raise ApiError(409, "already_customer_user", "You already have portal access with this organization")
    if account is None:
        account = CustomerAccount(organization_id=inv.organization_id, customer_id=inv.customer_id, user_id=user.id,
                                  role=inv.role, status="active", notification_prefs={"status_updates": True},
                                  invited_by_user_id=inv.invited_by_user_id)
        ctx.db.add(account)
    else:
        account.customer_id, account.role, account.status, account.revoked_at = inv.customer_id, inv.role, "active", None
    inv.accepted_at, inv.accepted_by_user_id = utcnow(), user.id
    ctx.db.flush()
    ctx.audit("customer.invitation_accepted", organization_id=org.id, target_type="customer_account",
              target_id=account.id)
    return Result({"organization": {"id": str(org.id), "name": org.name},
                   "customer": {"id": str(customer.id), "name": customer.name}, "role": account.role})


@portal
def dashboard(ctx: Ctx, account: CustomerAccount, customer: Customer) -> dict[str, Any]:
    repo = _repo(ctx)
    counts = dict(ctx.db.execute(select(Shipment.status, func.count()).where(
        Shipment.organization_id == ctx.org_id, Shipment.customer_id == customer.id).group_by(Shipment.status)).all())
    recent = ctx.db.execute(select(ShipmentEvent, Shipment).join(
        Shipment, (Shipment.id == ShipmentEvent.shipment_id) & (Shipment.organization_id == ShipmentEvent.organization_id))
        .where(ShipmentEvent.organization_id == ctx.org_id, Shipment.customer_id == customer.id,
               ShipmentEvent.status_to.is_not(None))
        .order_by(ShipmentEvent.occurred_at.desc()).limit(10)).unique().all()
    from .finance import portal_billing_summary
    return {"customer": {"id": str(customer.id), "name": customer.name, "customer_code": customer.customer_code},
            "organization": {"id": str(ctx.org_id), "name": ctx.organization.name},  # type: ignore[union-attr]
            "role": account.role,
            "counts": {"active": sum(n for st, n in counts.items() if st not in CLOSED + ("draft", "requested")),
                       "delivered": counts.get("delivered", 0), "pending_requests": counts.get("requested", 0),
                       "cancelled": counts.get("cancelled", 0), "total": sum(counts.values())},
            "recent_activity": [{"tracking_number": s.tracking_number, "shipment_id": str(s.id), "status": e.status_to,
                                 "label": PUBLIC_LABELS.get(e.status_to or "", e.status_to),
                                 "occurred_at": iso(e.occurred_at)} for e, s in recent],
            "billing": portal_billing_summary(ctx, repo, customer)}


@portal
def list_shipments(ctx: Ctx, account: CustomerAccount, customer: Customer) -> dict[str, Any]:
    limit, offset = page_params(ctx)
    repo = _repo(ctx)
    stmt = _mine(repo, customer)
    if ctx.query.get("status"):
        stmt = stmt.where(Shipment.status.in_([s for s in ctx.query["status"].split(",") if s]))
    if ctx.query.get("q"):
        term = ctx.query["q"].strip()[:60].upper()
        stmt = stmt.where(Shipment.tracking_number.contains(term, autoescape=True)
                          | Shipment.reference.contains(ctx.query["q"].strip()[:60], autoescape=True))
    total = repo.count(stmt)
    rows = ctx.db.scalars(stmt.order_by(Shipment.created_at.desc(), Shipment.id).limit(limit).offset(offset)).unique().all()
    return paged([_summary(s) for s in rows], total, limit, offset)


@portal
def get_shipment(ctx: Ctx, account: CustomerAccount, customer: Customer) -> dict[str, Any]:
    repo = _repo(ctx)
    return _detail(ctx, repo, _require_mine(ctx, repo, customer))


@portal
def request_shipment(ctx: Ctx, account: CustomerAccount, customer: Customer) -> Result:
    ctx.rate_limit(f"portal-shipments:account:{account.id}", 60, 3600)
    req = ctx.body(PortalShipmentRequest)
    if not req.parcels:
        raise ApiError(422, "validation_error", "Add at least one parcel to the request")
    repo = _repo(ctx)

    def effect() -> Result:
        shipment = _create(ctx, repo, req, source="user", origin="customer_portal",
                           status=ShipmentStatus.REQUESTED, customer_id=customer.id)
        ctx.db.refresh(shipment)
        ctx.audit("portal.shipment_requested", target_type="shipment", target_id=shipment.id)
        return Result(_detail(ctx, repo, shipment), 201)

    return run_idempotent(ctx, f"portal.shipment:{ctx.org_id}", header_key(ctx), ctx.raw_body, effect, required=False)


@portal
def cancel_shipment(ctx: Ctx, account: CustomerAccount, customer: Customer) -> dict[str, Any]:
    req = ctx.body(PortalCancel)
    repo = _repo(ctx)
    shipment = _require_mine(ctx, repo, customer, lock=True)
    if shipment.status in CUSTOMER_CANCELLABLE:
        apply_transition(ctx, repo, shipment, ShipmentStatus.CANCELLED, reason=f"Cancelled by customer: {req.reason}",
                         check_permission=False)
    elif shipment.status in CANCEL_REQUESTABLE and not _on_active_dispatch(ctx, shipment):
        if shipment.cancellation_requested_at is not None:
            raise ApiError(409, "cancellation_already_requested", "Cancellation has already been requested")
        shipment.cancellation_requested_at, shipment.cancellation_request_reason = utcnow(), req.reason
        shipment.version += 1
        record_event(ctx, repo, shipment, "cancellation_requested", description=f"Customer requested cancellation: "
                     f"{req.reason}")
    else:
        raise ApiError(409, "cannot_cancel", "This shipment can no longer be cancelled online; contact the courier")
    ctx.audit("portal.cancellation", target_type="shipment", target_id=shipment.id, status=shipment.status)
    ctx.db.flush()
    return _detail(ctx, repo, shipment)


@portal
def get_account(ctx: Ctx, account: CustomerAccount, customer: Customer) -> dict[str, Any]:
    return _account_view(account, customer)


def _account_view(account: CustomerAccount, customer: Customer) -> dict[str, Any]:
    return {"role": account.role, "notify_status_updates": bool((account.notification_prefs or {}).get("status_updates")),
            "customer": {"name": customer.name, "customer_code": customer.customer_code, "email": customer.email,
                         "phone": customer.phone, "tax_id": customer.tax_id,
                         "billing_address": {"line1": customer.billing_line1, "line2": customer.billing_line2,
                                             "city": customer.billing_city, "region": customer.billing_region,
                                             "postal_code": customer.billing_postal_code,
                                             "country_code": customer.billing_country_code},
                         "payment_terms_days": customer.payment_terms_days, "currency": customer.currency},
            "can_edit_contact": account.role == "customer_admin"}


@portal
def update_account(ctx: Ctx, account: CustomerAccount, customer: Customer) -> dict[str, Any]:
    req = ctx.body(PortalAccountUpdate)
    fields = req.model_dump(exclude_unset=True)
    if {"phone", "email"} & fields.keys():
        if account.role != "customer_admin":
            raise ApiError(403, "forbidden", "Only a customer administrator can change the company contact details")
        locked = ctx.db.scalar(select(Customer).where(Customer.organization_id == ctx.org_id,
                                                      Customer.id == customer.id).with_for_update())
        for key in ("phone", "email"):
            if key in fields:
                setattr(locked, key, fields[key])
        locked.version += 1
    if "notify_status_updates" in fields and fields["notify_status_updates"] is not None:
        account.notification_prefs = {**(account.notification_prefs or {}),
                                      "status_updates": fields["notify_status_updates"]}
    ctx.audit("portal.account_updated", target_type="customer_account", target_id=account.id, fields=sorted(fields))
    ctx.db.flush()
    return _account_view(account, customer)
