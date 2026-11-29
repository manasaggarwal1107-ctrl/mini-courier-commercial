"""Authentication and account workflows (application service layer)."""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update

from ..api.framework import Cookie, Ctx, Result, aware, iso, utcnow
from ..core.permissions import ROLE_LABELS, Role, permissions_for
from ..core.security import (ACCESS_COOKIE, CSRF_COOKIE, REFRESH_COOKIE, REFRESH_COOKIE_PATH, hash_token,
                             new_opaque_token, validate_password_strength)
from ..db.identity import ActionToken, AuthSession, Organization, OrganizationMembership, RefreshToken, User
from ..errors import ApiError
from ..schemas.identity import (ChangePasswordRequest, ForgotPasswordRequest, LoginRequest, RegisterRequest,
                                ResetPasswordRequest, TokenRequest, UpdateProfileRequest)
from .email import OutboundEmail

RESET_TTL = timedelta(hours=1)
VERIFY_TTL = timedelta(days=3)
INVALID_CREDENTIALS = ApiError(401, "invalid_credentials", "Email or password is incorrect")


# --------------------------------------------------------------- serializers
def user_dict(user: User) -> dict[str, Any]:
    return {"id": str(user.id), "email": user.email, "full_name": user.full_name, "status": user.status,
            "email_verified": user.email_verified_at is not None, "last_login_at": iso(user.last_login_at),
            "is_platform_admin": user.is_platform_admin, "created_at": iso(user.created_at)}


def membership_dict(m: OrganizationMembership) -> dict[str, Any]:
    org = m.organization
    return {"membership_id": str(m.id), "role": m.role, "role_label": ROLE_LABELS[Role(m.role)],
            "status": m.status, "permissions": sorted(str(p) for p in permissions_for(m.role)),
            "organization": {"id": str(org.id), "name": org.name, "slug": org.slug, "status": org.status,
                             "timezone": org.timezone}}


def me_payload(ctx: Ctx, user: User, session_id: uuid.UUID) -> dict[str, Any]:
    memberships = ctx.db.scalars(select(OrganizationMembership).where(
        OrganizationMembership.user_id == user.id, OrganizationMembership.status == "active")
        .order_by(OrganizationMembership.created_at)).all()
    from ..repositories.customer_accounts import own_customer_accounts
    accounts = own_customer_accounts(ctx.db, user.id, active_orgs_only=True)
    return {"user": user_dict(user), "memberships": [membership_dict(m) for m in memberships],
            "customer_accounts": [{"organization": {"id": str(o.id), "name": o.name},
                                   "customer": {"id": str(c.id), "name": c.name, "status": c.status},
                                   "role": a.role} for a, c, o in accounts],
            "csrf_token": ctx.services.tokens.csrf_for_session(session_id),
            "email_delivery": "configured" if ctx.services.mailer.configured else "not_configured"}


# ------------------------------------------------------------------- session
def _session_cookies(ctx: Ctx, session: AuthSession, refresh_token: str) -> list[Cookie]:
    tokens = ctx.services.tokens
    refresh_age = max(60, int((aware(session.expires_at) - utcnow()).total_seconds()))
    return [
        Cookie(ACCESS_COOKIE, tokens.issue_access(session.user_id, session.id), max_age=tokens.access_seconds,
               path="/api", samesite="lax"),
        Cookie(REFRESH_COOKIE, refresh_token, max_age=refresh_age, path=REFRESH_COOKIE_PATH, samesite="strict"),
        Cookie(CSRF_COOKIE, tokens.csrf_for_session(session.id), max_age=refresh_age, httponly=False, samesite="lax"),
    ]


def clear_cookies() -> list[Cookie]:
    return [Cookie(ACCESS_COOKIE, None, path="/api"), Cookie(REFRESH_COOKIE, None, path=REFRESH_COOKIE_PATH, samesite="strict"),
            Cookie(CSRF_COOKIE, None, httponly=False)]


def _issue_refresh(ctx: Ctx, session: AuthSession) -> str:
    token = new_opaque_token()
    ctx.db.add(RefreshToken(session_id=session.id, token_hash=hash_token(token), expires_at=session.expires_at))
    return token


def start_session(ctx: Ctx, user: User) -> tuple[AuthSession, list[Cookie]]:
    now = utcnow()
    session = AuthSession(id=uuid.uuid4(), user_id=user.id, expires_at=now + timedelta(days=ctx.services.settings.session_days),
                          last_seen_at=now, user_agent=ctx.user_agent, ip_address=ctx.ip)
    ctx.db.add(session)
    ctx.db.flush()
    return session, _session_cookies(ctx, session, _issue_refresh(ctx, session))


def revoke_sessions(ctx: Ctx, user_id: uuid.UUID, reason: str, *, keep: uuid.UUID | None = None) -> None:
    criteria = [AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None)]
    if keep is not None:
        criteria.append(AuthSession.id != keep)
    ctx.db.execute(update(AuthSession).where(*criteria).values(revoked_at=utcnow(), revoke_reason=reason))


# ------------------------------------------------------------------ workflows
def _password_problem(password: str, email: str) -> None:
    problem = validate_password_strength(password, email)
    if problem:
        raise ApiError(422, "weak_password", problem, [{"field": "password", "message": problem}])


def _send_action_email(ctx: Ctx, user: User, purpose: str, ttl: timedelta) -> bool:
    if not ctx.services.mailer.configured:
        return False
    ctx.db.execute(update(ActionToken).where(ActionToken.user_id == user.id, ActionToken.purpose == purpose,
                                             ActionToken.used_at.is_(None)).values(used_at=utcnow()))
    token = new_opaque_token()
    ctx.db.add(ActionToken(user_id=user.id, purpose=purpose, token_hash=hash_token(token), expires_at=utcnow() + ttl))
    base = (ctx.services.settings.public_base_url or "").rstrip("/")
    if purpose == "password_reset":
        subject, path = "Reset your Mini Courier password", "#/reset-password"
        intro = "A password reset was requested for your account. If this was not you, ignore this email."
    else:
        subject, path = "Verify your Mini Courier email", "#/verify-email"
        intro = "Confirm your email address for your Mini Courier account."
    body = f"{intro}\n\nOpen: {base}/{path}?token={token}\n\nThis link expires in {int(ttl.total_seconds() // 3600)} hour(s)."
    return ctx.services.mailer.deliver(OutboundEmail(to=user.email, subject=subject, body=body))


def register(ctx: Ctx) -> Result:
    ctx.rate_limit(f"register:ip:{ctx.ip}", 10, 3600)
    req = ctx.body(RegisterRequest)
    _password_problem(req.password, req.email)
    if ctx.db.scalar(select(User.id).where(User.email == req.email)):
        # Registration inherently reveals existing addresses; mitigated by the IP rate limit.
        raise ApiError(409, "email_in_use", "An account with this email already exists. Sign in instead.")
    user = User(id=uuid.uuid4(), email=req.email, full_name=req.full_name, status="active",
                password_hash=ctx.services.passwords.hash(req.password), password_changed_at=utcnow(),
                last_login_at=utcnow())
    ctx.db.add(user)
    ctx.db.flush()
    ctx.audit("user.registered", target_type="user", target_id=user.id, actor_user_id=user.id)
    if req.organization_name:
        from .organizations import create_organization_for
        create_organization_for(ctx, user, req.organization_name)
    _send_action_email(ctx, user, "email_verification", VERIFY_TTL)
    session, cookies = start_session(ctx, user)
    return Result(me_payload(ctx, user, session.id), 201, cookies)


def login(ctx: Ctx) -> Result:
    ctx.rate_limit(f"login:ip:{ctx.ip}", 30, 900)
    req = ctx.body(LoginRequest)
    email = req.email.strip().lower()
    ctx.rate_limit(f"login:email:{email}", 10, 900)
    user = ctx.db.scalar(select(User).where(User.email == email))
    ok = ctx.services.passwords.verify(user.password_hash if user else None, req.password)
    if not ok or user is None or user.status != "active":
        ctx.audit("auth.login_failed", target_type="user", target_id=user.id if user else None,
                  actor_user_id=user.id if user else None)
        # Commit the audit row, but answer with the same generic error for every failure cause.
        return Result({"error": {"code": INVALID_CREDENTIALS.code, "message": INVALID_CREDENTIALS.message,
                                 "details": None}}, 401)
    if ctx.services.passwords.needs_rehash(user.password_hash or ""):
        user.password_hash = ctx.services.passwords.hash(req.password)
    user.last_login_at = utcnow()
    session, cookies = start_session(ctx, user)
    ctx.services.limiter.reset(f"login:email:{email}")
    ctx.audit("auth.login", target_type="session", target_id=session.id, actor_user_id=user.id)
    return Result(me_payload(ctx, user, session.id), 200, cookies)


def refresh(ctx: Ctx) -> Result:
    ctx.rate_limit(f"refresh:ip:{ctx.ip}", 120, 900)
    presented = ctx.cookies.get(REFRESH_COOKIE)
    unauthenticated = Result({"error": {"code": "unauthenticated", "message": "Sign in to continue", "details": None}},
                             401, clear_cookies())
    if not presented:
        return unauthenticated
    row = ctx.db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(presented)).with_for_update())
    if row is None:
        return unauthenticated
    session = ctx.db.get(AuthSession, row.session_id, with_for_update=True)
    now = utcnow()
    if session is None or session.revoked_at is not None or aware(session.expires_at) <= now:
        return unauthenticated
    if row.used_at is not None:
        # Reuse of a rotated token means it was copied: revoke the whole session.
        session.revoked_at, session.revoke_reason = now, "refresh_token_reuse"
        ctx.audit("auth.refresh_reuse_detected", target_type="session", target_id=session.id,
                  actor_user_id=session.user_id)
        return unauthenticated
    user = ctx.db.get(User, session.user_id)
    if user is None or user.status != "active":
        return unauthenticated
    row.used_at = now
    session.last_seen_at = now
    cookies = _session_cookies(ctx, session, _issue_refresh(ctx, session))
    return Result({"ok": True, "csrf_token": ctx.services.tokens.csrf_for_session(session.id)}, 200, cookies)


def logout(ctx: Ctx) -> Result:
    session = ctx.auth_session
    if session is None and ctx.cookies.get(REFRESH_COOKIE):
        row = ctx.db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(ctx.cookies[REFRESH_COOKIE])))
        session = ctx.db.get(AuthSession, row.session_id) if row else None
    if session is not None and session.revoked_at is None:
        session.revoked_at, session.revoke_reason = utcnow(), "logout"
        ctx.audit("auth.logout", target_type="session", target_id=session.id, actor_user_id=session.user_id)
    return Result({"ok": True}, 200, clear_cookies())


def logout_all(ctx: Ctx) -> Result:
    revoke_sessions(ctx, ctx.user_id, "logout_all")
    ctx.audit("auth.logout_all", target_type="user", target_id=ctx.user_id)
    return Result({"ok": True}, 200, clear_cookies())


def list_sessions(ctx: Ctx) -> dict[str, Any]:
    """The caller's own active sessions (device list). IPs are truncated to a /24 or /48 prefix."""
    assert ctx.auth_session is not None
    rows = ctx.db.scalars(select(AuthSession).where(
        AuthSession.user_id == ctx.user_id, AuthSession.revoked_at.is_(None), AuthSession.expires_at > utcnow())
        .order_by(AuthSession.created_at.desc()).limit(50)).all()
    return {"items": [{"id": str(r.id), "created_at": iso(r.created_at), "last_seen_at": iso(r.last_seen_at),
                       "expires_at": iso(r.expires_at), "user_agent": r.user_agent,
                       "ip_prefix": _ip_prefix(r.ip_address), "current": r.id == ctx.auth_session.id}
                      for r in rows]}


def _ip_prefix(ip: str | None) -> str | None:
    if not ip:
        return None
    if ":" in ip:
        return ":".join(ip.split(":")[:3]) + "::/48"
    parts = ip.split(".")
    return ".".join(parts[:3]) + ".0/24" if len(parts) == 4 else None


def revoke_session(ctx: Ctx) -> Result:
    """Revoke one of the caller's own sessions (another user's id is indistinguishable from unknown)."""
    sid = ctx.path_uuid("session_id")
    row = ctx.db.scalar(select(AuthSession).where(AuthSession.id == sid, AuthSession.user_id == ctx.user_id))
    if row is None:
        raise ApiError(404, "session_not_found", "Session not found")
    if row.revoked_at is None:
        row.revoked_at, row.revoke_reason = utcnow(), "user_revoked"
    ctx.audit("auth.session_revoked", target_type="session", target_id=sid)
    current = ctx.auth_session is not None and ctx.auth_session.id == sid
    return Result({"ok": True, "current": current}, 200, clear_cookies() if current else [])


def me(ctx: Ctx) -> dict[str, Any]:
    assert ctx.user is not None and ctx.auth_session is not None
    return me_payload(ctx, ctx.user, ctx.auth_session.id)


def update_profile(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(UpdateProfileRequest)
    assert ctx.user is not None
    ctx.user.full_name = req.full_name
    return user_dict(ctx.user)


def forgot_password(ctx: Ctx) -> Result:
    ctx.rate_limit(f"forgot:ip:{ctx.ip}", 10, 3600)
    req = ctx.body(ForgotPasswordRequest)
    email = req.email.strip().lower()
    ctx.rate_limit(f"forgot:email:{email}", 3, 3600)
    user = ctx.db.scalar(select(User).where(User.email == email))
    if user is not None and user.status == "active":
        _send_action_email(ctx, user, "password_reset", RESET_TTL)
        ctx.audit("auth.password_reset_requested", target_type="user", target_id=user.id, actor_user_id=user.id)
    # Identical response whether or not the account exists.
    return Result({"ok": True, "email_delivery": "configured" if ctx.services.mailer.configured else "not_configured",
                   "message": "If an account exists for that email, reset instructions have been sent."}, 202)


def _consume_action_token(ctx: Ctx, token: str, purpose: str) -> User:
    row = ctx.db.scalar(select(ActionToken).where(ActionToken.token_hash == hash_token(token),
                                                  ActionToken.purpose == purpose).with_for_update())
    if row is None or row.used_at is not None or aware(row.expires_at) <= utcnow():
        raise ApiError(400, "invalid_token", "This link is invalid or has expired. Request a new one.")
    user = ctx.db.get(User, row.user_id)
    if user is None or user.status != "active":
        raise ApiError(400, "invalid_token", "This link is invalid or has expired. Request a new one.")
    row.used_at = utcnow()
    return user


def reset_password(ctx: Ctx) -> Result:
    ctx.rate_limit(f"reset:ip:{ctx.ip}", 20, 3600)
    req = ctx.body(ResetPasswordRequest)
    user = _consume_action_token(ctx, req.token, "password_reset")
    _password_problem(req.new_password, user.email)
    user.password_hash = ctx.services.passwords.hash(req.new_password)
    user.password_changed_at = utcnow()
    revoke_sessions(ctx, user.id, "password_reset")
    ctx.audit("auth.password_reset", target_type="user", target_id=user.id, actor_user_id=user.id)
    return Result({"ok": True}, 200, clear_cookies())


def change_password(ctx: Ctx) -> Result:
    ctx.rate_limit(f"change-password:user:{ctx.user_id}", 10, 900)
    req = ctx.body(ChangePasswordRequest)
    user = ctx.user
    assert user is not None and ctx.auth_session is not None
    if not ctx.services.passwords.verify(user.password_hash, req.current_password):
        raise ApiError(400, "invalid_current_password", "Current password is incorrect",
                       [{"field": "current_password", "message": "Current password is incorrect"}])
    _password_problem(req.new_password, user.email)
    user.password_hash = ctx.services.passwords.hash(req.new_password)
    user.password_changed_at = utcnow()
    revoke_sessions(ctx, user.id, "password_changed", keep=ctx.auth_session.id)
    ctx.audit("auth.password_changed", target_type="user", target_id=user.id)
    return Result({"ok": True})


def verify_email(ctx: Ctx) -> dict[str, Any]:
    ctx.rate_limit(f"verify:ip:{ctx.ip}", 20, 3600)
    user = _consume_action_token(ctx, ctx.body(TokenRequest).token, "email_verification")
    if user.email_verified_at is None:
        user.email_verified_at = utcnow()
        ctx.audit("auth.email_verified", target_type="user", target_id=user.id, actor_user_id=user.id)
    return {"ok": True}


def resend_verification(ctx: Ctx) -> Result:
    ctx.rate_limit(f"verify-resend:user:{ctx.user_id}", 3, 3600)
    assert ctx.user is not None
    if ctx.user.email_verified_at is not None:
        return Result({"ok": True, "already_verified": True})
    sent = _send_action_email(ctx, ctx.user, "email_verification", VERIFY_TTL)
    return Result({"ok": True, "email_delivery": "configured" if sent else "not_configured"}, 202)
