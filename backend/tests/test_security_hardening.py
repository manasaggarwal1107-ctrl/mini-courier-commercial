"""Phase 12 hardening: key rotation, sessions, logging redaction, body cap, failure modes, storage."""
from __future__ import annotations

import io
import json
import logging
import threading
import uuid
from datetime import datetime, timezone

import jwt
import pytest

from app.core.observability import RedactingJsonFormatter, redact
from app.core.security import DatabaseRateLimiter, TokenService, key_id
from app.core.storage import (LocalDevObjectStorage, S3CompatibleObjectStorage, S3Config,
                              UnconfiguredObjectStorage, build_storage)
from app.errors import ApiError
from api_support import invitation_token

OLD, NEW = "o" * 40, "n" * 40


# ------------------------------------------------------------- key rotation
def test_tokens_carry_kid_and_survive_rotation_during_overlap():
    sid, uid = uuid.uuid4(), uuid.uuid4()
    before = TokenService(OLD, 15)
    token = before.issue_access(uid, sid)
    assert jwt.get_unverified_header(token)["kid"] == key_id(OLD)
    csrf = before.csrf_for_session(sid)
    during = TokenService(NEW, 15, previous_secrets=(OLD,))
    assert during.decode_access(token).session_id == sid          # old token still valid
    assert during.csrf_valid(sid, csrf)                              # old CSRF still valid
    assert jwt.get_unverified_header(during.issue_access(uid, sid))["kid"] == key_id(NEW)
    after = TokenService(NEW, 15)
    assert after.decode_access(token) is None                        # overlap over: rejected
    assert not after.csrf_valid(sid, csrf)


def test_unknown_kid_tampered_and_legacy_tokens():
    sid, uid = uuid.uuid4(), uuid.uuid4()
    svc = TokenService(NEW, 15)
    forged = jwt.encode({"sub": str(uid), "sid": str(sid), "typ": "access", "iss": "mini-courier-commercial",
                         "iat": 0, "exp": 9999999999}, "attacker-key" * 4, algorithm="HS256",
                        headers={"kid": key_id(NEW)})
    assert svc.decode_access(forged) is None
    unknown = jwt.encode({"sub": str(uid)}, NEW, algorithm="HS256", headers={"kid": "deadbeefdeadbeef"})
    assert svc.decode_access(unknown) is None
    legacy = jwt.encode({"sub": str(uid), "sid": str(sid), "typ": "access", "iss": "mini-courier-commercial",
                         "iat": 0, "exp": 9999999999}, NEW, algorithm="HS256")   # pre-Phase-12: no kid
    assert svc.decode_access(legacy).user_id == uid
    none_alg = jwt.encode({"sub": str(uid), "sid": str(sid), "typ": "access"}, "", algorithm="none") \
        if "none" in jwt.algorithms.get_default_algorithms() else "x.y."
    assert svc.decode_access(none_alg) is None


# ----------------------------------------------------------------- sessions
def test_session_list_and_targeted_revocation(make_user, app):
    from api_support import ApiUser
    user = make_user("Sessions Org")
    second = ApiUser(app)
    second.login(user.email, user.password)
    items = user.get("/api/v1/auth/sessions").json()["items"]
    assert len(items) == 2 and sum(i["current"] for i in items) == 1
    assert all("ip_address" not in i for i in items)
    other = next(i for i in items if not i["current"])
    assert user.delete(f"/api/v1/auth/sessions/{other['id']}").json() == {"ok": True, "current": False}
    assert second.get("/api/v1/auth/me").status_code == 401            # revocation is immediate
    stranger = make_user("Stranger Org")
    mine = user.get("/api/v1/auth/sessions").json()["items"][0]["id"]
    assert stranger.delete(f"/api/v1/auth/sessions/{mine}").status_code == 404
    assert user.get("/api/v1/auth/me").status_code == 200


def test_invitations_require_verified_email_when_configured(make_user, app):
    app.state.services.settings.__dict__["require_verified_email"] = True   # frozen dataclass: test-only override
    try:
        owner = make_user("Verify Org")
        invitee = make_user(None)
        token = invitation_token(app, owner.post(f"{owner.org}/invitations", {"email": invitee.email, "role": "viewer"}))
        r = invitee.post("/api/v1/invitations/accept", {"token": token})
        assert r.status_code == 403 and r.json()["error"]["code"] == "email_not_verified"
    finally:
        app.state.services.settings.__dict__["require_verified_email"] = None


# ------------------------------------------------------- logging & headers
def test_structured_logs_redact_secrets():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(RedactingJsonFormatter())
    logger = logging.getLogger("courier.test.redaction")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        jwt_like = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJlc2lnbmF0dXJl"
        logger.info(f"auth header Bearer abc.def.ghi token {jwt_like}",
                    extra={"password": "hunter2-hunter2", "refresh_token": "r" * 40, "authorization": "Bearer x",
                           "api_key": "mck_" + "a" * 30, "shipment_count": 3})
        line = json.loads(stream.getvalue().strip())
    finally:
        logger.removeHandler(handler)
    blob = json.dumps(line)
    for secret in ("hunter2", "r" * 40, jwt_like, "abc.def.ghi", "mck_" + "a" * 30):
        assert secret not in blob
    assert line["shipment_count"] == 3 and line["password"] == "[REDACTED]"
    assert redact({"nested": {"client_secret": "s"}}) == {"nested": {"client_secret": "[REDACTED]"}}


def test_every_response_has_request_id_and_hardened_headers(make_user):
    user = make_user("Header Org")
    r = user.get("/api/v1/auth/me", headers={"X-Request-ID": "corr-12345678"})
    assert len(r.headers["x-request-id"]) == 32 and r.headers["x-request-id"] != "corr-12345678"
    for header in ("content-security-policy", "x-content-type-options", "referrer-policy",
                   "permissions-policy", "cross-origin-opener-policy", "cross-origin-resource-policy"):
        assert header in r.headers
    csp = r.headers["content-security-policy"]
    assert "object-src 'none'" in csp and "frame-ancestors 'none'" in csp and "unsafe-eval" not in csp
    assert r.headers["cache-control"] == "no-store"


def test_body_cap_applies_to_legacy_planner_routes(make_user):
    user = make_user("Body Cap Org")
    big = "x" * 1_100_000
    r = user.request("POST", "/api/v1/parcels/import", content=json.dumps({"format": "csv", "content": big}),
                     headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"


def test_unexpected_errors_are_generic_and_carry_a_request_id(app):
    from starlette.testclient import TestClient
    from starlette.routing import Route
    from app.errors import unexpected_handler

    async def boom(_):
        raise RuntimeError("secret internal detail /etc/passwd")
    app.router.routes.insert(0, Route("/api/v1/__boom", boom))
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.get("/api/v1/__boom")
    assert r.status_code == 500 and "secret internal detail" not in r.text
    assert r.json()["error"]["details"]["request_id"] == r.headers["x-request-id"]
    assert unexpected_handler is not None


# --------------------------------------------------------- failure behaviour
class _BrokenSessions:
    def begin(self):
        from sqlalchemy.exc import OperationalError
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))


def test_rate_limiter_backend_failure_fails_closed():
    from sqlalchemy.exc import OperationalError
    limiter = DatabaseRateLimiter(_BrokenSessions())
    with pytest.raises(OperationalError):     # surfaces as 503 service_unavailable, never "allowed"
        limiter.hit("login:ip:1.2.3.4", 10, 60)


def test_database_rate_limiter_is_atomic_under_concurrency(app, is_postgres):
    if not is_postgres:
        pytest.skip("Concurrency semantics are verified on PostgreSQL")
    limiter = DatabaseRateLimiter(app.state.services.sessions)
    key, results = f"concurrency:{uuid.uuid4()}", []
    lock = threading.Lock()

    def worker():
        for _ in range(10):
            ok = limiter.hit(key, 25, 300)
            with lock:
                results.append(ok)
    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 60 and results.count(True) == 25


# ------------------------------------------------------------------ storage
AWS_EXAMPLE = S3Config(endpoint="https://s3.amazonaws.com", bucket="examplebucket", region="us-east-1",
                       access_key_id="AKIAIOSFODNN7EXAMPLE",
                       secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", path_style=False)


def test_sigv4_presign_matches_the_aws_published_example():
    """AWS S3 docs, 'Authenticating Requests: Using Query Parameters' example."""
    url = S3CompatibleObjectStorage(AWS_EXAMPLE).presign(
        "GET", "test.txt", 86400, now=datetime(2013, 5, 24, tzinfo=timezone.utc))
    assert url.startswith("https://examplebucket.s3.amazonaws.com/test.txt?X-Amz-Algorithm=AWS4-HMAC-SHA256")
    assert url.endswith("X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404")


def test_s3_adapter_maps_provider_failures_and_limits_url_lifetime():
    import urllib.error

    def refused(req, timeout):
        raise urllib.error.URLError("connection refused")

    def missing(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)
    storage = S3CompatibleObjectStorage(AWS_EXAMPLE, opener=refused)
    with pytest.raises(ApiError) as exc:
        storage.put("org/pod/x.png", b"data", "image/png")
    assert exc.value.status == 503 and exc.value.code == "storage_unavailable"
    with pytest.raises(ApiError) as exc:
        S3CompatibleObjectStorage(AWS_EXAMPLE, opener=missing).get("org/pod/x.png")
    assert exc.value.status == 404
    with pytest.raises(ValueError):
        storage.signed_download_url("org/pod/x.png", 3600)
    with pytest.raises(ValueError):
        storage.presign("GET", "../escape", 60)
    with pytest.raises(RuntimeError):
        S3CompatibleObjectStorage(S3Config("http://insecure", "b", "r", "a", "s"))


def test_storage_factory_never_silently_uses_dev_storage_in_production(monkeypatch, tmp_path):
    assert isinstance(build_storage("production", None, None), UnconfiguredObjectStorage)
    with pytest.raises(RuntimeError):
        build_storage("production", "local_dev", None)
    monkeypatch.delenv("COURIER_OBJECT_STORAGE_BUCKET", raising=False)
    with pytest.raises(RuntimeError, match="requires"):
        build_storage("production", "s3", None)
    local = LocalDevObjectStorage(tmp_path)
    local.put("org/pod/a.png", b"x", "image/png")
    with pytest.raises(ValueError):
        local.put("org/pod/a.png", b"y", "image/png")                     # no overwrite
    local.delete("org/pod/a.png")
    with pytest.raises(ApiError):
        local.get("org/pod/a.png")
