"""Organization onboarding, membership management, invitations and platform administration."""
from __future__ import annotations

import re
import secrets
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from ..api.framework import Ctx, Result, aware, iso, page_params, paged, utcnow
from ..core.permissions import (ROLE_LABELS, ROLE_PERMISSIONS, Permission, Role, can_assign_role,
                                can_manage_member)
from ..core.security import hash_token, new_opaque_token
from ..db.identity import (AuditEvent, Organization, OrganizationInvitation, OrganizationMembership, User)
from ..errors import ApiError
from ..schemas.identity import (InvitationCreate, MembershipUpdate, OrganizationCreate, OrganizationStatusUpdate,
                                OrganizationUpdate, TokenRequest)
from .email import OutboundEmail, delivery_result
from .identity import membership_dict, revoke_sessions

INVITATION_TTL = timedelta(days=7)
_RESERVED = {"api", "admin", "app", "www", "platform", "support", "billing", "static", "assets"}


def org_dict(org: Organization) -> dict[str, Any]:
    return {"id": str(org.id), "name": org.name, "slug": org.slug, "status": org.status,
            "contact_email": org.contact_email, "contact_phone": org.contact_phone,
            "country_code": org.country_code, "timezone": org.timezone,
            "settings": {k: v for k, v in (org.settings or {}).items() if k in {"default_currency", "default_service_type"}},
            "created_at": iso(org.created_at), "updated_at": iso(org.updated_at)}


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:50].strip("-")
    return slug if len(slug) >= 3 else f"org-{slug}".strip("-")


def _unique_slug(ctx: Ctx, wanted: str | None, name: str) -> str:
    if wanted:
        if wanted in _RESERVED or ctx.db.scalar(select(Organization.id).where(Organization.slug == wanted)):
            raise ApiError(409, "slug_taken", "That organization URL name is already taken",
                           [{"field": "slug", "message": "Already taken"}])
        return wanted
    base = _slugify(name)
    if base.startswith("legacy-"):
        base = f"org-{base}"
    candidate = base
    while candidate in _RESERVED or ctx.db.scalar(select(Organization.id).where(Organization.slug == candidate)):
        candidate = f"{base[:54]}-{secrets.token_hex(3)}"
    return candidate


def create_organization_for(ctx: Ctx, user: User, name: str, extra: OrganizationCreate | None = None) -> Organization:
    data = extra or OrganizationCreate(name=name)
    org = Organization(id=uuid.uuid4(), name=data.name, slug=_unique_slug(ctx, data.slug, data.name), status="active",
                       contact_email=data.contact_email or user.email, contact_phone=data.contact_phone,
                       country_code=data.country_code, timezone=data.timezone,
                       settings={"default_currency": "INR", "default_service_type": "standard"})
    ctx.db.add(org)
    ctx.db.flush()
    membership = OrganizationMembership(organization_id=org.id, user_id=user.id, role=Role.OWNER.value, status="active")
    ctx.db.add(membership)
    ctx.db.flush()
    # Phase 15: every new organization starts on the trial plan (subscriptions is RLS-protected).
    from ..db.tenancy import tenant_scope
    from .commercial import start_trial
    with tenant_scope(ctx.db, org.id):
        start_trial(ctx.db, org.id)
        ctx.db.flush()
    ctx.audit("organization.created", organization_id=org.id, actor_user_id=user.id, target_type="organization",
              target_id=org.id)
    return org


# ---------------------------------------------------------------- endpoints
def create_organization(ctx: Ctx) -> Result:
    ctx.rate_limit(f"org-create:user:{ctx.user_id}", 10, 86400)
    req = ctx.body(OrganizationCreate)
    assert ctx.user is not None
    org = create_organization_for(ctx, ctx.user, req.name, req)
    membership = ctx.db.scalar(select(OrganizationMembership).where(
        OrganizationMembership.organization_id == org.id, OrganizationMembership.user_id == ctx.user_id))
    return Result({"organization": org_dict(org), "membership": membership_dict(membership)}, 201)


def list_my_organizations(ctx: Ctx) -> dict[str, Any]:
    rows = ctx.db.scalars(select(OrganizationMembership).where(
        OrganizationMembership.user_id == ctx.user_id, OrganizationMembership.status == "active")
        .order_by(OrganizationMembership.created_at)).all()
    return {"items": [membership_dict(m) for m in rows]}


def get_organization(ctx: Ctx) -> dict[str, Any]:
    assert ctx.organization is not None and ctx.membership is not None
    return {"organization": org_dict(ctx.organization), "membership": membership_dict(ctx.membership)}


def update_organization(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(OrganizationUpdate)
    org = ctx.organization
    assert org is not None
    fields = req.model_dump(exclude_unset=True)
    if "slug" in fields and fields["slug"] and fields["slug"] != org.slug:
        org.slug = _unique_slug(ctx, fields["slug"], org.name)
    for key in ("name", "contact_email", "contact_phone", "country_code", "timezone"):
        if key in fields and (fields[key] is not None or key not in {"name", "timezone"}):
            setattr(org, key, fields[key])
    settings = dict(org.settings or {})
    for key in ("default_currency", "default_service_type"):
        if fields.get(key):
            settings[key] = fields[key]
    org.settings = settings
    ctx.audit("organization.updated", target_type="organization", target_id=org.id, fields=sorted(fields))
    return {"organization": org_dict(org)}


def roles_matrix(_: Ctx) -> dict[str, Any]:
    return {"roles": [{"role": role.value, "label": ROLE_LABELS[role],
                       "permissions": sorted(str(p) for p in ROLE_PERMISSIONS[role])} for role in Role],
            "permissions": [p.value for p in Permission]}


def _member_dict(m: OrganizationMembership) -> dict[str, Any]:
    return {"membership_id": str(m.id), "user": {"id": str(m.user.id), "email": m.user.email,
                                                 "full_name": m.user.full_name, "status": m.user.status},
            "role": m.role, "role_label": ROLE_LABELS[Role(m.role)], "status": m.status,
            "joined_at": iso(m.created_at), "revoked_at": iso(m.revoked_at)}


def list_members(ctx: Ctx) -> dict[str, Any]:
    limit, offset = page_params(ctx, 50, 200)
    status = ctx.query.get("status", "active")
    criteria = [OrganizationMembership.organization_id == ctx.org_id]
    if status in {"active", "revoked"}:
        criteria.append(OrganizationMembership.status == status)
    total = ctx.db.scalar(select(func.count()).select_from(OrganizationMembership).where(*criteria)) or 0
    rows = ctx.db.scalars(select(OrganizationMembership).where(*criteria)
                          .order_by(OrganizationMembership.created_at).limit(limit).offset(offset)).all()
    return paged([_member_dict(m) for m in rows], total, limit, offset)


def _target_membership(ctx: Ctx) -> OrganizationMembership:
    target = ctx.db.scalar(select(OrganizationMembership).where(
        OrganizationMembership.id == ctx.path_uuid("membership_id"),
        OrganizationMembership.organization_id == ctx.org_id).with_for_update(of=OrganizationMembership))
    if target is None:
        raise ApiError(404, "member_not_found", "Member not found")
    return target


def _active_owner_count(ctx: Ctx) -> int:
    return ctx.db.scalar(select(func.count()).select_from(OrganizationMembership).where(
        OrganizationMembership.organization_id == ctx.org_id, OrganizationMembership.role == Role.OWNER.value,
        OrganizationMembership.status == "active")) or 0


def update_member(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(MembershipUpdate)
    target = _target_membership(ctx)
    actor = ctx.membership
    assert actor is not None
    if target.id == actor.id:
        raise ApiError(403, "cannot_change_own_role", "You cannot change your own role")
    if target.status != "active":
        raise ApiError(409, "member_inactive", "This membership has been revoked")
    if not can_manage_member(actor.role, target.role) or not can_assign_role(actor.role, req.role.value):
        raise ApiError(403, "forbidden", "Your role does not allow assigning this role to this member")
    if target.role == Role.OWNER.value and req.role is not Role.OWNER and _active_owner_count(ctx) <= 1:
        raise ApiError(409, "last_owner", "An organization must keep at least one owner")
    previous = target.role
    target.role = req.role.value
    ctx.audit("membership.role_changed", target_type="membership", target_id=target.id,
              user_id=str(target.user_id), previous_role=previous, new_role=req.role.value)
    return _member_dict(target)


def _revoke(ctx: Ctx, target: OrganizationMembership, action: str) -> None:
    if target.status != "active":
        raise ApiError(409, "member_inactive", "This membership is already revoked")
    if target.role == Role.OWNER.value and _active_owner_count(ctx) <= 1:
        raise ApiError(409, "last_owner", "An organization must keep at least one owner")
    target.status, target.revoked_at, target.revoked_by_user_id = "revoked", utcnow(), ctx.user_id
    ctx.audit(action, target_type="membership", target_id=target.id, user_id=str(target.user_id), role=target.role)


def revoke_member(ctx: Ctx) -> dict[str, Any]:
    target = _target_membership(ctx)
    actor = ctx.membership
    assert actor is not None
    if target.id == actor.id:
        raise ApiError(403, "use_leave", "Use 'leave organization' to remove yourself")
    if not can_manage_member(actor.role, target.role):
        raise ApiError(403, "forbidden", "Your role does not allow removing this member")
    _revoke(ctx, target, "membership.revoked")
    return {"ok": True}


def leave_organization(ctx: Ctx) -> dict[str, Any]:
    assert ctx.membership is not None
    _revoke(ctx, ctx.membership, "membership.left")
    return {"ok": True}


# -------------------------------------------------------------- invitations
def _invitation_dict(inv: OrganizationInvitation) -> dict[str, Any]:
    now = utcnow()
    state = ("accepted" if inv.accepted_at else "revoked" if inv.revoked_at
             else "expired" if aware(inv.expires_at) <= now else "pending")
    return {"id": str(inv.id), "email": inv.email, "role": inv.role, "role_label": ROLE_LABELS[Role(inv.role)],
            "state": state, "expires_at": iso(inv.expires_at), "created_at": iso(inv.created_at)}


def list_invitations(ctx: Ctx) -> dict[str, Any]:
    rows = ctx.db.scalars(select(OrganizationInvitation).where(OrganizationInvitation.organization_id == ctx.org_id)
                          .order_by(OrganizationInvitation.created_at.desc()).limit(200)).all()
    return {"items": [_invitation_dict(r) for r in rows]}


def create_invitation(ctx: Ctx) -> Result:
    ctx.rate_limit(f"invite:org:{ctx.org_id}", 50, 3600)
    req = ctx.body(InvitationCreate)
    from .commercial import check_limit
    check_limit(ctx, "users")
    assert ctx.membership is not None and ctx.organization is not None
    if not can_assign_role(ctx.membership.role, req.role.value):
        raise ApiError(403, "forbidden", "Your role does not allow inviting members with this role")
    existing_user = ctx.db.scalar(select(User).where(User.email == req.email))
    if existing_user is not None and ctx.db.scalar(select(OrganizationMembership.id).where(
            OrganizationMembership.organization_id == ctx.org_id, OrganizationMembership.user_id == existing_user.id,
            OrganizationMembership.status == "active")):
        raise ApiError(409, "already_member", "This person is already a member of the organization")
    now = utcnow()
    for old in ctx.db.scalars(select(OrganizationInvitation).where(
            OrganizationInvitation.organization_id == ctx.org_id, OrganizationInvitation.email == req.email,
            OrganizationInvitation.accepted_at.is_(None), OrganizationInvitation.revoked_at.is_(None))):
        old.revoked_at = now
    token = new_opaque_token()
    inv = OrganizationInvitation(organization_id=ctx.org_id, email=req.email, role=req.role.value,
                                 token_hash=hash_token(token), invited_by_user_id=ctx.user_id,
                                 expires_at=now + INVITATION_TTL)
    ctx.db.add(inv)
    ctx.db.flush()
    base = (ctx.services.settings.public_base_url or "").rstrip("/")
    accept_path = f"/#/accept-invite?token={token}"
    delivered = ctx.services.mailer.deliver(OutboundEmail(
        to=req.email, subject=f"You're invited to {ctx.organization.name} on Mini Courier",
        body=f"You have been invited to join {ctx.organization.name} as {ROLE_LABELS[req.role]}.\n\n"
             f"Accept: {base}{accept_path}\n\nThe invitation expires in 7 days.")) if ctx.services.mailer.configured else False
    ctx.audit("invitation.created", target_type="invitation", target_id=inv.id, email=req.email, role=req.role.value)
    # Only its hash is stored. The one-time link is returned to the inviting administrator
    # ONLY when this server has no mail transport at all (development/test without SMTP;
    # production refuses to start without SMTP), so local onboarding still works.
    body = {"invitation": _invitation_dict(inv), "email_delivery": delivery_result(ctx.services.mailer, delivered)}
    if not ctx.services.mailer.configured:
        body["accept_path"] = accept_path
    return Result(body, 201)


def revoke_invitation(ctx: Ctx) -> dict[str, Any]:
    inv = ctx.db.scalar(select(OrganizationInvitation).where(
        OrganizationInvitation.id == ctx.path_uuid("invitation_id"),
        OrganizationInvitation.organization_id == ctx.org_id))
    if inv is None:
        raise ApiError(404, "invitation_not_found", "Invitation not found")
    if inv.accepted_at is None and inv.revoked_at is None:
        inv.revoked_at = utcnow()
        ctx.audit("invitation.revoked", target_type="invitation", target_id=inv.id)
    return {"invitation": _invitation_dict(inv)}


def accept_invitation(ctx: Ctx) -> Result:
    ctx.rate_limit(f"invite-accept:user:{ctx.user_id}", 20, 3600)
    token = ctx.body(TokenRequest).token
    inv = ctx.db.scalar(select(OrganizationInvitation).where(
        OrganizationInvitation.token_hash == hash_token(token)).with_for_update())
    user = ctx.user
    assert user is not None
    invalid = ApiError(400, "invalid_invitation", "This invitation is invalid, expired or for a different email address")
    if (inv is None or inv.accepted_at or inv.revoked_at or aware(inv.expires_at) <= utcnow()
            or inv.email != user.email):
        raise invalid
    if ctx.services.settings.invitations_require_verified_email and user.email_verified_at is None:
        raise ApiError(403, "email_not_verified", "Verify your email address before accepting this invitation")
    org = ctx.db.get(Organization, inv.organization_id)
    if org is None or org.status != "active":
        raise invalid
    membership = ctx.db.scalar(select(OrganizationMembership).where(
        OrganizationMembership.organization_id == inv.organization_id, OrganizationMembership.user_id == user.id))
    if membership is None:
        membership = OrganizationMembership(organization_id=inv.organization_id, user_id=user.id, role=inv.role,
                                            status="active", invited_by_user_id=inv.invited_by_user_id)
        ctx.db.add(membership)
    elif membership.status == "active":
        raise ApiError(409, "already_member", "You are already a member of this organization")
    else:
        membership.status, membership.role = "active", inv.role
        membership.revoked_at = membership.revoked_by_user_id = None
        membership.invited_by_user_id = inv.invited_by_user_id
    inv.accepted_at, inv.accepted_by_user_id = utcnow(), user.id
    ctx.db.flush()
    ctx.audit("invitation.accepted", organization_id=org.id, target_type="membership", target_id=membership.id,
              role=inv.role)
    ctx.db.refresh(membership)
    return Result({"membership": membership_dict(membership)}, 200)


def list_audit_events(ctx: Ctx) -> dict[str, Any]:
    limit, offset = page_params(ctx, 50, 200)
    criteria = [AuditEvent.organization_id == ctx.org_id]
    total = ctx.db.scalar(select(func.count()).select_from(AuditEvent).where(*criteria)) or 0
    rows = ctx.db.execute(select(AuditEvent, User.email).outerjoin(User, User.id == AuditEvent.actor_user_id)
                          .where(*criteria).order_by(AuditEvent.created_at.desc()).limit(limit).offset(offset)).all()
    return paged([{"id": str(e.id), "action": e.action, "actor_email": email, "target_type": e.target_type,
                   "target_id": e.target_id, "details": e.details, "created_at": iso(e.created_at)}
                  for e, email in rows], total, limit, offset)


# ------------------------------------------------------------ platform admin
def _require_platform_admin(ctx: Ctx) -> None:
    if ctx.user is None or not ctx.user.is_platform_admin:
        raise ApiError(403, "forbidden", "Platform administrator access is required")


def platform_list_organizations(ctx: Ctx) -> dict[str, Any]:
    """Platform operators see organization metadata only - never tenant business data."""
    _require_platform_admin(ctx)
    limit, offset = page_params(ctx, 50, 200)
    total = ctx.db.scalar(select(func.count()).select_from(Organization)) or 0
    counts = dict(ctx.db.execute(select(OrganizationMembership.organization_id, func.count())
                                 .where(OrganizationMembership.status == "active")
                                 .group_by(OrganizationMembership.organization_id)).all())
    rows = ctx.db.scalars(select(Organization).order_by(Organization.created_at).limit(limit).offset(offset)).all()
    return paged([{**org_dict(o), "active_members": counts.get(o.id, 0)} for o in rows], total, limit, offset)


def platform_set_status(ctx: Ctx) -> dict[str, Any]:
    _require_platform_admin(ctx)
    req = ctx.body(OrganizationStatusUpdate)
    org = ctx.db.get(Organization, ctx.path_uuid("org_id"))
    if org is None:
        raise ApiError(404, "organization_not_found", "Organization not found")
    if org.status == "legacy_quarantine":
        raise ApiError(409, "legacy_quarantine", "Claim legacy workspaces with scripts/claim_legacy_workspace.py")
    previous, org.status = org.status, req.status
    ctx.audit("organization.status_changed", organization_id=org.id, target_type="organization", target_id=org.id,
              previous=previous, status=req.status)
    return {"organization": org_dict(org)}


__all__ = ["create_organization_for", "revoke_sessions"]
