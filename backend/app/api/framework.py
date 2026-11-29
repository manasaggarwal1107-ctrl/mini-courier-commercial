"""Request pipeline for the commercial API.

Every business endpoint is declared through :func:`endpoint`, which is the single
choke point for: origin/CSRF checks, authentication, tenant (organization)
resolution from a verified membership, permission enforcement and one database
transaction per request. Handlers receive a :class:`Ctx` and never see raw
requests, so they cannot accidentally skip these steps.
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Optional, Type, TypeVar

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ..core.permissions import Permission, permissions_for
from ..core.security import (ACCESS_COOKIE, CSRF_HEADER, PasswordService, RateLimiter, TokenService)
from ..core.observability import annotate
from ..core.settings import AppSettings
from ..db.identity import AuditEvent, AuthSession, Organization, OrganizationMembership, User
from ..db.tenancy import bind_tenant
from ..errors import ApiError

log = logging.getLogger("courier.api")
M = TypeVar("M", bound=BaseModel)
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
MAX_BODY_BYTES = 1_000_000


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def aware(value: Optional[datetime]) -> Optional[datetime]:
    """SQLite returns naive datetimes for timezone-aware columns; normalise to UTC."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def iso(value: Optional[datetime]) -> Optional[str]:
    value = aware(value)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if value else None


def constraint_text(exc: IntegrityError) -> str:
    """Best-effort constraint identification across PostgreSQL and SQLite."""
    orig = exc.orig
    diag = getattr(orig, "diag", None)
    name = getattr(diag, "constraint_name", None) if diag is not None else None
    return f"{name or ''} {orig}"


@dataclass
class Services:
    settings: AppSettings
    sessions: sessionmaker[Session]
    passwords: PasswordService
    tokens: TokenService
    limiter: Any
    mailer: Any
    storage: Any = None


@dataclass
class Cookie:
    name: str
    value: Optional[str]          # None deletes the cookie
    max_age: Optional[int] = None
    path: str = "/"
    httponly: bool = True
    samesite: str = "lax"


@dataclass
class Result:
    data: Any
    status: int = 200
    cookies: list[Cookie] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict)
    raw: Optional[bytes] = None          # binary/CSV bodies (data is then the media type)


@dataclass
class Ctx:
    services: Services
    db: Session
    method: str
    path_params: dict[str, Any]
    query: dict[str, str]
    raw_body: Any
    headers: dict[str, str]
    cookies: dict[str, str]
    ip: str
    user_agent: Optional[str]
    user: Optional[User] = None
    auth_session: Optional[AuthSession] = None
    organization: Optional[Organization] = None
    membership: Optional[OrganizationMembership] = None
    permissions: frozenset[str] = frozenset()
    raw_bytes: bytes = b""                      # exact request bytes (webhook signature verification)
    api_key_id: Optional[uuid.UUID] = None      # set when authenticated by an organization API key
    api_key_org: Optional[uuid.UUID] = None
    api_key_scopes: tuple[str, ...] = ()

    # ---------------------------------------------------------------- helpers
    @property
    def org_id(self) -> uuid.UUID:
        if self.organization is None:
            raise RuntimeError("Tenant context was not resolved for this endpoint")
        return self.organization.id

    @property
    def user_id(self) -> uuid.UUID:
        if self.user is None:
            raise RuntimeError("Authenticated user is required")
        return self.user.id

    def body(self, model: Type[M]) -> M:
        if self.raw_body is None:
            raise ApiError(400, "invalid_json", "Request body must be valid JSON")
        return model.model_validate(self.raw_body)

    def query_model(self, model: Type[M]) -> M:
        return model.model_validate(self.query)

    def path_uuid(self, name: str) -> uuid.UUID:
        try:
            return uuid.UUID(str(self.path_params[name]))
        except (KeyError, ValueError):
            raise ApiError(404, "not_found", "The requested resource does not exist") from None

    def require(self, permission: Permission | str) -> None:
        if str(permission) not in self.permissions:
            raise ApiError(403, "forbidden", "Your role does not allow this action")

    def has(self, permission: Permission | str) -> bool:
        return str(permission) in self.permissions

    def rate_limit(self, key: str, limit: int, window_seconds: float) -> None:
        settings = self.services.settings
        if settings.environment == "test":
            limit *= settings.test_rate_limit_multiplier
        if not self.services.limiter.hit(key, limit, window_seconds):
            raise ApiError(429, "rate_limited", "Too many attempts. Please wait and try again.")

    def audit(self, action: str, *, target_type: str | None = None, target_id: Any = None,
              organization_id: uuid.UUID | None = None, actor_user_id: uuid.UUID | None = None,
              **details: Any) -> None:
        org = organization_id if organization_id is not None else (self.organization.id if self.organization else None)
        actor = actor_user_id if actor_user_id is not None else (self.user.id if self.user else None)
        self.db.add(AuditEvent(organization_id=org, actor_user_id=actor, action=action, target_type=target_type,
                               target_id=str(target_id) if target_id is not None else None,
                               details={k: v for k, v in details.items() if v is not None},
                               ip_address=self.ip, created_at=utcnow()))


# ----------------------------------------------------------------- resolution
def _check_origin(request: Request, settings: AppSettings) -> None:
    """Reject browser-originated cross-site writes (defence in depth beside CSRF tokens)."""
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise ApiError(403, "cross_site_request", "Cross-site requests are not allowed")
    origin = request.headers.get("origin")
    if not origin:
        return
    expected = {f"{request.url.scheme}://{request.headers.get('host', '')}"}
    if settings.public_base_url:
        expected.add(settings.public_base_url.rstrip("/"))
    if origin.rstrip("/") not in expected:
        raise ApiError(403, "cross_site_request", "Cross-site requests are not allowed")


def _authenticate_api_key(ctx: Ctx, presented: str) -> None:
    """Organization API key: acts as its creator; tenant + scope checks happen in resolve_tenant."""
    from ..db.platform import ApiKey
    from ..services.integrations import lookup_api_key
    ctx.rate_limit(f"api-key-auth:ip:{ctx.ip}", 300, 60)
    found = lookup_api_key(ctx.db, presented)
    if found is None:
        raise ApiError(401, "invalid_api_key", "The API key is invalid, expired or revoked")
    key_id, org_id = found
    bind_tenant(ctx.db, org_id)
    key = ctx.db.scalar(select(ApiKey).where(ApiKey.organization_id == org_id, ApiKey.id == key_id))
    user = ctx.db.get(User, key.created_by_user_id) if key else None
    if key is None or user is None or user.status != "active":
        raise ApiError(401, "invalid_api_key", "The API key is invalid, expired or revoked")
    ctx.user, ctx.api_key_id = user, key.id
    ctx.api_key_org, ctx.api_key_scopes = org_id, tuple(key.scopes or ())


def authenticate(ctx: Ctx, *, required: bool) -> None:
    token = ctx.cookies.get(ACCESS_COOKIE)
    via_cookie = True
    auth_header = ctx.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token, via_cookie = auth_header[7:].strip(), False
        if token.startswith("mck_"):
            _authenticate_api_key(ctx, token)
            return
    claims = ctx.services.tokens.decode_access(token) if token else None
    session = ctx.db.get(AuthSession, claims.session_id) if claims else None
    now = utcnow()
    valid = (session is not None and claims is not None and session.user_id == claims.user_id
             and session.revoked_at is None and aware(session.expires_at) > now)
    user = ctx.db.get(User, session.user_id) if valid and session else None
    if user is None or user.status != "active":
        if required:
            raise ApiError(401, "unauthenticated", "Sign in to continue")
        return
    if via_cookie and ctx.method in UNSAFE_METHODS:
        if not ctx.services.tokens.csrf_valid(session.id, ctx.headers.get(CSRF_HEADER)):
            raise ApiError(403, "csrf_failed", "Security token missing or invalid. Refresh the page and try again.")
    ctx.user, ctx.auth_session = user, session
    last_seen = aware(session.last_seen_at)
    if last_seen is None or (now - last_seen).total_seconds() > 300:
        session.last_seen_at = now


def resolve_tenant(ctx: Ctx, organization_id: Any) -> None:
    """Tenant context comes only from an ACTIVE membership of the authenticated user.

    A client-supplied organization id merely *selects* among the user's own
    memberships; unknown and foreign organizations are indistinguishable (404).
    """
    try:
        org_uuid = uuid.UUID(str(organization_id))
    except (TypeError, ValueError):
        raise ApiError(404, "organization_not_found", "Organization not found") from None
    if ctx.api_key_id is not None and org_uuid != ctx.api_key_org:
        raise ApiError(404, "organization_not_found", "Organization not found")
    membership = ctx.db.scalar(select(OrganizationMembership).where(
        OrganizationMembership.organization_id == org_uuid,
        OrganizationMembership.user_id == ctx.user_id,
        OrganizationMembership.status == "active"))
    if membership is None:
        raise ApiError(404, "organization_not_found", "Organization not found")
    org = membership.organization
    if org.status != "active":
        raise ApiError(403, "organization_inactive", f"This organization is {org.status.replace('_', ' ')}")
    ctx.organization, ctx.membership = org, membership
    ctx.permissions = frozenset(str(p) for p in permissions_for(membership.role))
    if ctx.api_key_id is not None:
        from ..services.integrations import api_key_permissions
        ctx.permissions = ctx.permissions & api_key_permissions(list(ctx.api_key_scopes))
    # Database-enforced isolation: every tenant table query in this transaction is
    # now limited by RLS to this verified organization (no-op on SQLite).
    bind_tenant(ctx.db, org.id)


def client_ip(request: Request, settings: AppSettings) -> str:
    """Socket peer, or the address appended by the N-th trusted proxy (COURIER_TRUSTED_PROXY_HOPS)."""
    peer = request.client.host if request.client else "unknown"
    hops = settings.trusted_proxy_hops
    if hops > 0:
        chain = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
        if len(chain) >= hops:
            return chain[-hops][:64]
    return peer


# ------------------------------------------------------------------- endpoint
def _serialise(response: Result, settings: AppSettings) -> Response:
    if response.raw is not None:
        resp: Response = Response(response.raw, status_code=response.status, media_type=str(response.data))
    else:
        resp = JSONResponse(response.data, status_code=response.status)
    for key, value in response.headers.items():
        resp.headers[key] = value
    for cookie in response.cookies:
        if cookie.value is None:
            resp.delete_cookie(cookie.name, path=cookie.path, secure=settings.secure_cookies,
                               httponly=cookie.httponly, samesite=cookie.samesite)
        else:
            resp.set_cookie(cookie.name, cookie.value, max_age=cookie.max_age, path=cookie.path,
                            secure=settings.secure_cookies, httponly=cookie.httponly, samesite=cookie.samesite)
    resp.headers["Cache-Control"] = "no-store"
    return resp


class RouteDeclarationError(RuntimeError):
    """A route was declared without an explicit authorization decision (raised at app build time)."""


def endpoint(services_ref: Callable[[], Services], path: str, methods: Iterable[str],
             handler: Callable[[Ctx], Any], *, auth: str = "required", tenant: bool = False,
             permission: Optional[Permission] = None, commercial_exempt: bool = False,
             any_member: bool = False, api_keys: bool = False) -> Route:
    """Build a Starlette route.

    ``auth``: "required" | "optional" | "none". ``tenant=True`` resolves
    ``{org_id}`` from the path through the caller's membership. ``permission`` is
    checked after tenant resolution; handlers may call ``ctx.require`` for
    finer-grained, data-dependent checks.

    Authorization contract (enforced when the route is BUILT, so a mistake fails at startup):
    * every tenant route declares either a coarse ``permission`` or ``any_member=True``
      (an explicit decision that any active member may call it, e.g. leaving);
    * organization API keys are DENIED unless the route opts in with ``api_keys=True``,
      which additionally requires a declared ``permission``. The key's effective
      permissions are (creator's current role) intersected with (key scopes).
    """
    method_list = list(methods)
    if tenant and permission is None and not any_member:
        raise RouteDeclarationError(f"{method_list} {path}: tenant route needs a permission or any_member=True")
    if any_member and permission is not None:
        raise RouteDeclarationError(f"{method_list} {path}: any_member and permission are mutually exclusive")
    if api_keys and (not tenant or permission is None):
        raise RouteDeclarationError(f"{method_list} {path}: api_keys=True requires a tenant route with a permission")

    async def route(request: Request) -> Response:
        services = services_ref()
        raw_body = None
        payload = b""
        if request.method in UNSAFE_METHODS:
            _check_origin(request, services.settings)
            payload = await request.body()
            if len(payload) > MAX_BODY_BYTES:
                raise ApiError(413, "payload_too_large", "Request body is too large")
            if payload:
                try:
                    raw_body = json.loads(payload)
                except (ValueError, RecursionError):   # RecursionError: hostile, deeply nested bodies
                    raise ApiError(400, "invalid_json", "Request body must be valid JSON") from None
        client = client_ip(request, services.settings)
        base = dict(services=services, method=request.method, path_params=dict(request.path_params),
                    query=dict(request.query_params), raw_body=raw_body,
                    headers={k.lower(): v for k, v in request.headers.items()}, cookies=dict(request.cookies),
                    ip=client, user_agent=(request.headers.get("user-agent") or "")[:255] or None,
                    raw_bytes=payload)

        def run() -> Result:
            with services.sessions.begin() as db:
                ctx = Ctx(db=db, **base)
                if auth != "none":
                    authenticate(ctx, required=auth == "required")
                if tenant:
                    resolve_tenant(ctx, ctx.path_params.get("org_id"))
                annotate(organization_id=ctx.organization.id if ctx.organization else None,
                         actor_user_id=ctx.user.id if ctx.user else None, operation=handler.__name__)
                if ctx.api_key_id is not None:
                    if not tenant:
                        raise ApiError(401, "api_key_not_allowed", "API keys can only call organization endpoints")
                    if not api_keys:   # fail closed: only routes that explicitly opt in
                        raise ApiError(403, "api_key_not_allowed", "This endpoint is not available to API keys")
                    from ..services.integrations import meter_api_request
                    meter_api_request(ctx)
                if permission is not None:
                    ctx.require(permission)
                if tenant and ctx.method in UNSAFE_METHODS and not commercial_exempt:
                    # Phase 15: new work needs a subscription in good standing (reads never blocked).
                    from ..services.commercial import require_writes
                    require_writes(ctx)
                try:
                    out = handler(ctx)
                    db.flush()
                except IntegrityError as exc:
                    log.info("Integrity conflict: %s", type(exc.orig).__name__)
                    raise ApiError(409, "conflict", "The change conflicts with existing data") from None
                return out if isinstance(out, Result) else Result(out)

        result = await run_in_threadpool(run)
        return _serialise(result, services.settings)

    built = Route(path, route, methods=method_list)
    built.authz = {"auth": auth, "tenant": tenant, "permission": str(permission) if permission else None,  # type: ignore[attr-defined]
                   "any_member": any_member, "api_keys": api_keys, "commercial_exempt": commercial_exempt}
    return built


def page_params(ctx: Ctx, default_limit: int = 25, max_limit: int = 100) -> tuple[int, int]:
    try:
        limit = int(ctx.query.get("limit", default_limit))
        offset = int(ctx.query.get("offset", 0))
    except ValueError:
        raise ApiError(422, "validation_error", "limit and offset must be integers") from None
    if not 1 <= limit <= max_limit or not 0 <= offset <= 1_000_000:
        raise ApiError(422, "validation_error", f"limit must be 1-{max_limit} and offset 0-1000000")
    return limit, offset


def paged(items: list[Any], total: int, limit: int, offset: int) -> dict[str, Any]:
    return {"items": items, "pagination": {"limit": limit, "offset": offset, "total": total}}
