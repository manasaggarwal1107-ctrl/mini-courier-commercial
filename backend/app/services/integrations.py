"""Integrations (Phase 14): organization API keys and signed, idempotent webhooks.

API keys
--------
``Authorization: Bearer mck_...``. Only SHA-256 digests are stored; the secret is shown
once. A key acts AS ITS CREATOR with permissions = (creator's CURRENT role permissions)
intersected with (the key's scopes), so revoking the creator's membership or downgrading
their role immediately limits the key. Keys work only on ``/api/v1/organizations/{org}``
routes of their own organization, need the ``api_access`` plan feature, are rate limited
per key, and every call is metered (``api_requests``, daily counter).

Webhooks
--------
* Subscriptions per endpoint and event type; versioned payloads (``"version": 1``).
* Signing: ``Courier-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, f"{t}.{body}")>``.
  Receivers must check the signature and reject timestamps older than 5 minutes
  (replay protection) and de-duplicate on ``Courier-Event-Id`` (at-least-once delivery).
* The per-endpoint secret is DERIVED: HMAC(COURIER_WEBHOOK_SIGNING_KEY, endpoint id +
  generation). Nothing secret is stored in the database; rotating bumps the generation.
* Delivery runs in the worker (``webhook_delivery`` jobs, retried with backoff, each
  attempt recorded in ``webhook_deliveries``). Payloads carry identifiers and statuses
  only - no names, addresses, phone numbers or e-mails.
* SSRF guard: https only, redirects are never followed, and the resolved address must be public, except
  ``http://localhost``/``127.0.0.1`` targets in development/test.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import timedelta
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, text

from ..api.framework import Ctx, Result, iso, page_params, paged, utcnow
from ..core.permissions import Permission as P
from ..core.security import hash_token
from ..db.customers import BackgroundJob
from ..db.platform import API_KEY_SCOPES, WEBHOOK_EVENTS, ApiKey, WebhookDelivery, WebhookEndpoint
from ..errors import ApiError
from ..repositories.tenant import TenantRepository
from . import commercial

SCOPE_PERMISSIONS: dict[str, frozenset[str]] = {
    "shipments:read": frozenset({P.SHIPMENTS_VIEW}),
    "shipments:write": frozenset({P.SHIPMENTS_VIEW, P.SHIPMENTS_CREATE, P.SHIPMENTS_UPDATE}),
    "tracking:read": frozenset({P.SHIPMENTS_VIEW}),
    "dispatch:read": frozenset({P.DISPATCH_VIEW}),
    "analytics:read": frozenset({P.ANALYTICS_VIEW}),
}
KEY_PREFIX = "mck_"
API_RATE_PER_MINUTE = int(os.getenv("COURIER_API_KEY_RATE_PER_MINUTE", "600"))
_EPHEMERAL_SIGNING_KEY = secrets.token_urlsafe(48)


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect would send the delivery to an address that was never validated (SSRF): refuse all."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise urllib.error.HTTPError(req.full_url, code, "redirect not followed", headers, fp)


_NO_REDIRECT_OPENER = urllib.request.build_opener(_RefuseRedirects)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ApiKeyIn(Strict):
    name: str = Field(min_length=2, max_length=80)
    scopes: list[str] = Field(min_length=1, max_length=len(API_KEY_SCOPES))
    expires_in_days: Optional[int] = Field(default=90, ge=1, le=730)

    @field_validator("scopes")
    @classmethod
    def _scopes(cls, v: list[str]) -> list[str]:
        unknown = sorted(set(v) - set(API_KEY_SCOPES))
        if unknown:
            raise ValueError(f"Unknown scopes: {', '.join(unknown)}")
        return sorted(set(v))


class WebhookIn(Strict):
    url: str = Field(min_length=10, max_length=500)
    events: list[str] = Field(min_length=1, max_length=len(WEBHOOK_EVENTS))
    description: Optional[str] = Field(default=None, max_length=200)

    @field_validator("events")
    @classmethod
    def _events(cls, v: list[str]) -> list[str]:
        unknown = sorted(set(v) - set(WEBHOOK_EVENTS))
        if unknown:
            raise ValueError(f"Unknown events: {', '.join(unknown)}")
        return sorted(set(v))


class WebhookPatch(Strict):
    active: Optional[bool] = None
    events: Optional[list[str]] = None


# ---------------------------------------------------------------- API keys
def _key_dict(k: ApiKey) -> dict[str, Any]:
    return {"id": str(k.id), "name": k.name, "prefix": k.prefix, "scopes": k.scopes, "created_at": iso(k.created_at),
            "expires_at": iso(k.expires_at), "last_used_at": iso(k.last_used_at), "revoked_at": iso(k.revoked_at)}


def create_api_key(ctx: Ctx) -> Result:
    commercial.require_feature(ctx, "api_access")
    if ctx.api_key_id:
        raise ApiError(403, "forbidden", "API keys cannot create API keys")
    req = ctx.body(ApiKeyIn)
    secret = KEY_PREFIX + secrets.token_urlsafe(32)
    now = utcnow()
    key = TenantRepository(ctx.db, ctx.org_id).add(ApiKey(
        name=req.name, prefix=secret[:12], key_hash=hash_token(secret), scopes=req.scopes,
        created_by_user_id=ctx.user_id, created_at=now,
        expires_at=now + timedelta(days=req.expires_in_days) if req.expires_in_days else None))
    ctx.db.flush()
    ctx.audit("api_key.created", target_type="api_key", target_id=key.id, scopes=",".join(req.scopes))
    return Result({**_key_dict(key), "secret": secret,
                   "note": "Store this secret now - it is shown only once and cannot be recovered."}, 201)


def list_api_keys(ctx: Ctx) -> dict[str, Any]:
    repo = TenantRepository(ctx.db, ctx.org_id)
    return {"items": [_key_dict(k) for k in ctx.db.scalars(repo.select(ApiKey).order_by(ApiKey.created_at.desc()))],
            "scopes": list(API_KEY_SCOPES)}


def revoke_api_key(ctx: Ctx) -> dict[str, Any]:
    key = TenantRepository(ctx.db, ctx.org_id).require(ApiKey, ctx.path_uuid("key_id"), "api_key")
    key.revoked_at = key.revoked_at or utcnow()
    ctx.audit("api_key.revoked", target_type="api_key", target_id=key.id)
    return _key_dict(key)


def lookup_api_key(db, presented: str) -> Optional[tuple[uuid.UUID, uuid.UUID]]:
    """(key id, organization id) for a valid, unrevoked, unexpired key - via SECURITY DEFINER on PostgreSQL."""
    digest = hash_token(presented)
    if db.get_bind().dialect.name == "postgresql":
        row = db.execute(text("SELECT key_id, organization_id FROM courier_api_key_lookup(:h)"), {"h": digest}).first()
        return (row[0], row[1]) if row else None
    row = db.execute(select(ApiKey.id, ApiKey.organization_id).where(
        ApiKey.key_hash == digest, ApiKey.revoked_at.is_(None))).first()
    if row is None:
        return None
    key = db.get(ApiKey, row[0])
    if key and key.expires_at and (key.expires_at.replace(tzinfo=key.expires_at.tzinfo or utcnow().tzinfo) <= utcnow()):
        return None
    return (row[0], row[1])


def api_key_permissions(scopes: list[str]) -> frozenset[str]:
    out: set[str] = set()
    for scope in scopes:
        out |= {str(p) for p in SCOPE_PERMISSIONS.get(scope, frozenset())}
    return frozenset(out)


def meter_api_request(ctx: Ctx) -> None:
    """Runs after tenant resolution for every API-key request: rate limit, plan feature, quota, metering."""
    ctx.rate_limit(f"api-key:{ctx.api_key_id}", API_RATE_PER_MINUTE, 60)
    key = ctx.db.get(ApiKey, ctx.api_key_id)          # only for requests the route actually allows
    last = key.last_used_at.replace(tzinfo=key.last_used_at.tzinfo or utcnow().tzinfo) if key and key.last_used_at else None
    if key is not None and (last is None or (utcnow() - last).total_seconds() > 300):
        key.last_used_at = utcnow()
    ent = commercial.entitlements_for(ctx.db, ctx.org_id)
    if not ent.features.get("api_access", False):
        raise ApiError(402, "feature_not_in_plan", f"Your plan ({ent.plan_name}) does not include API access")
    day = utcnow().strftime("%Y-%m-%d")
    limit = commercial.entitlements_for(ctx.db, ctx.org_id).limits.get("api_requests_per_day")
    if limit is not None and commercial.usage_total(ctx.db, ctx.org_id, "api_requests",
                                                    utcnow().replace(hour=0, minute=0, second=0, microsecond=0)) >= limit:
        raise ApiError(429, "api_quota_exceeded", "The daily API request quota of your plan is used up")
    commercial.record_usage(ctx.db, ctx.org_id, "api_requests", f"day:{day}", counter=True)


# ---------------------------------------------------------------- webhooks
def signing_key() -> str:
    key = os.getenv("COURIER_WEBHOOK_SIGNING_KEY") or ""
    return key if len(key) >= 32 else _EPHEMERAL_SIGNING_KEY


def endpoint_secret(endpoint: WebhookEndpoint) -> str:
    raw = hmac.new(signing_key().encode(), f"webhook:{endpoint.id}:{endpoint.secret_generation}".encode(),
                   hashlib.sha256).hexdigest()
    return f"whsec_{raw}"


def sign_payload(secret: str, body: bytes, timestamp: Optional[int] = None) -> str:
    ts = int(time.time()) if timestamp is None else timestamp
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def verify_signature(secret: str, body: bytes, header: str, *, tolerance_s: int = 300, now: Optional[float] = None) -> bool:
    """Reference receiver-side check (also documented for integrators)."""
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        ts = int(parts["t"])
    except (ValueError, KeyError):
        return False
    if abs((time.time() if now is None else now) - ts) > tolerance_s:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts.get("v1", ""))


def _validate_url(url: str, environment: str, *, resolve: bool) -> None:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    local_ok = environment in {"development", "test"} and host in {"localhost", "127.0.0.1"}
    if parsed.scheme != "https" and not (parsed.scheme == "http" and local_ok):
        raise ApiError(422, "invalid_webhook_url", "Webhook URLs must use https")
    if not host or parsed.username or parsed.password:
        raise ApiError(422, "invalid_webhook_url", "Webhook URL must have a host and no credentials")
    if local_ok or not resolve:
        return
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except OSError:
        raise ApiError(422, "invalid_webhook_url", "Webhook host does not resolve") from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise ApiError(422, "invalid_webhook_url", "Webhook URL resolves to a non-public address")


def _endpoint_dict(e: WebhookEndpoint) -> dict[str, Any]:
    return {"id": str(e.id), "url": e.url, "description": e.description, "events": e.events, "active": e.active,
            "secret_generation": e.secret_generation, "created_at": iso(e.created_at),
            "disabled_reason": e.disabled_reason}


def create_webhook(ctx: Ctx) -> Result:
    commercial.require_feature(ctx, "webhooks")
    req = ctx.body(WebhookIn)
    _validate_url(req.url, ctx.services.settings.environment, resolve=False)
    endpoint = TenantRepository(ctx.db, ctx.org_id).add(WebhookEndpoint(
        url=req.url, events=req.events, description=req.description, active=True, secret_generation=1,
        created_by_user_id=ctx.user_id, created_at=utcnow()))
    ctx.db.flush()
    ctx.audit("webhook.created", target_type="webhook_endpoint", target_id=endpoint.id)
    return Result({**_endpoint_dict(endpoint), "signing_secret": endpoint_secret(endpoint)}, 201)


def list_webhooks(ctx: Ctx) -> dict[str, Any]:
    repo = TenantRepository(ctx.db, ctx.org_id)
    return {"items": [_endpoint_dict(e) for e in ctx.db.scalars(repo.select(WebhookEndpoint)
                                                                .order_by(WebhookEndpoint.created_at.desc()))],
            "events": list(WEBHOOK_EVENTS)}


def update_webhook(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(WebhookPatch)
    e = TenantRepository(ctx.db, ctx.org_id).require(WebhookEndpoint, ctx.path_uuid("webhook_id"), "webhook")
    if req.events is not None:
        e.events = WebhookIn(url=e.url, events=req.events).events
    if req.active is not None:
        e.active, e.disabled_reason = req.active, None if req.active else "disabled_by_user"
    ctx.audit("webhook.updated", target_type="webhook_endpoint", target_id=e.id)
    return _endpoint_dict(e)


def rotate_webhook_secret(ctx: Ctx) -> dict[str, Any]:
    e = TenantRepository(ctx.db, ctx.org_id).require(WebhookEndpoint, ctx.path_uuid("webhook_id"), "webhook", lock=True)
    e.secret_generation += 1
    ctx.audit("webhook.secret_rotated", target_type="webhook_endpoint", target_id=e.id)
    return {**_endpoint_dict(e), "signing_secret": endpoint_secret(e)}


def webhook_deliveries(ctx: Ctx) -> dict[str, Any]:
    repo = TenantRepository(ctx.db, ctx.org_id)
    e = repo.require(WebhookEndpoint, ctx.path_uuid("webhook_id"), "webhook")
    limit, offset = page_params(ctx)
    stmt = repo.select(WebhookDelivery, WebhookDelivery.endpoint_id == e.id)
    rows = ctx.db.scalars(stmt.order_by(WebhookDelivery.created_at.desc()).limit(limit).offset(offset)).all()
    return paged([{"id": str(d.id), "event_id": d.event_id, "event_type": d.event_type, "attempt": d.attempt,
                   "status": d.status, "response_status": d.response_status, "error": d.error,
                   "duration_ms": d.duration_ms, "created_at": iso(d.created_at)} for d in rows],
                 repo.count(stmt), limit, offset)


def send_test_event(ctx: Ctx) -> dict[str, Any]:
    e = TenantRepository(ctx.db, ctx.org_id).require(WebhookEndpoint, ctx.path_uuid("webhook_id"), "webhook")
    event_id = emit_event(ctx.db, ctx.org_id, "shipment.status_changed",
                          {"test": True, "shipment_id": None, "status": "in_transit"}, only_endpoint=e.id)
    return {"queued": event_id is not None, "event_id": event_id}


def emit_event(db, organization_id: uuid.UUID, event_type: str, data: dict[str, Any], *,
               only_endpoint: Optional[uuid.UUID] = None) -> Optional[str]:
    """Queue one delivery job per subscribed active endpoint, in the caller's transaction."""
    stmt = select(WebhookEndpoint).where(WebhookEndpoint.organization_id == organization_id,
                                         WebhookEndpoint.active.is_(True))
    if only_endpoint is not None:
        stmt = stmt.where(WebhookEndpoint.id == only_endpoint)
    endpoints = [e for e in db.scalars(stmt) if only_endpoint is not None or event_type in (e.events or [])]
    if not endpoints:
        return None
    event_id = f"evt_{uuid.uuid4().hex}"
    event = {"id": event_id, "type": event_type, "version": 1, "created_at": iso(utcnow()),
             "organization_id": str(organization_id), "data": data}
    for e in endpoints:
        db.add(BackgroundJob(organization_id=organization_id, job_type="webhook_delivery",
                             dedupe_key=f"{event_id}:{e.id}", payload={"endpoint_id": str(e.id), "event": event},
                             status="queued", attempts=0, max_attempts=8, run_after=utcnow(), created_at=utcnow()))
    return event_id


def deliver(db, job: BackgroundJob, _mailer: Any, _base_url: str, *, opener=None, environment: Optional[str] = None) -> dict[str, Any]:
    """Worker handler for ``webhook_delivery`` jobs (runs inside the job's tenant transaction)."""
    from .jobs import JobFailed
    try:
        endpoint_id = uuid.UUID(str(job.payload.get("endpoint_id")))
    except ValueError:
        raise JobFailed("invalid payload") from None
    e = TenantRepository(db, job.organization_id).get(WebhookEndpoint, endpoint_id)
    if e is None:
        raise JobFailed("endpoint_not_found")
    if not e.active:
        return {"status": "skipped", "reason": "endpoint_inactive"}
    env = environment or os.getenv("APP_ENV", "development")
    event = job.payload.get("event") or {}
    body = json.dumps(event, separators=(",", ":"), sort_keys=True).encode()
    started = time.monotonic()
    status_code, error = None, None
    try:
        _validate_url(e.url, env, resolve=True)
        req = urllib.request.Request(e.url, data=body, method="POST", headers={
            "Content-Type": "application/json", "User-Agent": "MiniCourier-Webhooks/1",
            "Courier-Event-Id": str(event.get("id")), "Courier-Event-Type": str(event.get("type")),
            "Courier-Signature": sign_payload(endpoint_secret(e), body)})
        with (opener or _NO_REDIRECT_OPENER.open)(req, timeout=10) as resp:
            status_code = resp.status
    except urllib.error.HTTPError as exc:
        status_code = exc.code
        error = f"HTTP {exc.code} redirect not followed" if 300 <= exc.code < 400 else f"HTTP {exc.code}"
    except ApiError as exc:
        error = exc.code
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        error = type(exc).__name__
    ok = status_code is not None and 200 <= status_code < 300
    TenantRepository(db, job.organization_id).add(WebhookDelivery(
        endpoint_id=e.id, event_id=str(event.get("id"))[:64], event_type=str(event.get("type"))[:40],
        attempt=job.attempts, status="succeeded" if ok else "failed", response_status=status_code,
        error=error, duration_ms=int((time.monotonic() - started) * 1000), created_at=utcnow()))
    if not ok:
        raise JobFailed(error or f"HTTP {status_code}")
    commercial.record_usage(db, job.organization_id, "webhook_deliveries", f"{event.get('id')}:{e.id}")
    return {"status": "succeeded", "response_status": status_code}
