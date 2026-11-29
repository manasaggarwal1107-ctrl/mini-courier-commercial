"""Phase 03: authentication, sessions, CSRF, password workflows and credential hygiene."""
from __future__ import annotations

import json
import logging
import uuid

import pytest
from sqlalchemy import select

from api_support import ApiUser

PASSWORD = "correct horse battery 9"


def _email() -> str:
    return f"auth-{uuid.uuid4().hex[:10]}@example.com"


def test_register_creates_user_org_owner_and_session(make_user):
    user = make_user("Swift Couriers")
    me = user.me
    assert me["user"]["email"] == user.email
    assert len(me["memberships"]) == 1
    membership = me["memberships"][0]
    assert membership["role"] == "owner"
    assert "organization.ownership" in membership["permissions"]
    assert membership["organization"]["name"].startswith("Swift Couriers")
    assert me["csrf_token"]
    # The session works for follow-up requests.
    assert user.get("/api/v1/auth/me").status_code == 200


def test_register_without_org_then_onboard_organization(make_user):
    user = make_user(None)
    assert user.me["memberships"] == []
    r = user.post("/api/v1/organizations", {"name": "Late Onboarding Logistics", "timezone": "Asia/Kolkata",
                                            "country_code": "in"})
    assert r.status_code == 201, r.text
    assert r.json()["organization"]["country_code"] == "IN"
    assert r.json()["membership"]["role"] == "owner"
    assert len(user.refresh_me()["memberships"]) == 1


def test_registration_validation(app):
    user = ApiUser(app)
    weak = user.post("/api/v1/auth/register", {"email": _email(), "full_name": "W", "password": "short"})
    assert weak.status_code == 422 and weak.json()["error"]["code"] == "weak_password"
    bad_email = user.post("/api/v1/auth/register", {"email": "nope", "full_name": "W", "password": PASSWORD})
    assert bad_email.status_code == 422
    # Mass assignment of server-owned fields is rejected outright.
    escalate = user.post("/api/v1/auth/register", {"email": _email(), "full_name": "W", "password": PASSWORD,
                                                   "is_platform_admin": True})
    assert escalate.status_code == 422


def test_duplicate_registration_is_rejected_case_insensitively(make_user, app):
    first = make_user(None)
    again = ApiUser(app).post("/api/v1/auth/register", {"email": first.email.upper(), "full_name": "X",
                                                         "password": PASSWORD})
    assert again.status_code == 409


def test_login_logout_and_generic_failures(make_user, app):
    user = make_user(None)
    fresh = ApiUser(app)
    wrong = fresh.post("/api/v1/auth/login", {"email": user.email, "password": "wrong password 123"})
    unknown = fresh.post("/api/v1/auth/login", {"email": _email(), "password": "wrong password 123"})
    # Identical response for wrong password and unknown account (no enumeration).
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    ok = fresh.post("/api/v1/auth/login", {"email": user.email.upper(), "password": PASSWORD})
    assert ok.status_code == 200
    assert fresh.get("/api/v1/auth/me").status_code == 200
    out = fresh.post("/api/v1/auth/logout")
    assert out.status_code == 200
    assert fresh.get("/api/v1/auth/me").status_code == 401


def test_logout_revokes_server_session_even_if_access_token_is_replayed(make_user, app):
    user = make_user(None)
    stolen_access = user.client.cookies.get("mc_access")
    assert user.post("/api/v1/auth/logout").status_code == 200
    replay = ApiUser(app)
    r = replay.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {stolen_access}"})
    assert r.status_code == 401


def test_cookie_attributes(app):
    user = ApiUser(app)
    r = user.post("/api/v1/auth/register", {"email": _email(), "full_name": "C", "password": PASSWORD})
    cookies = r.headers.get_list("set-cookie")
    access = next(c for c in cookies if c.startswith("mc_access="))
    refresh = next(c for c in cookies if c.startswith("mc_refresh="))
    csrf = next(c for c in cookies if c.startswith("mc_csrf="))
    assert "HttpOnly" in access and "SameSite=lax" in access and "Path=/api" in access
    assert "HttpOnly" in refresh and "SameSite=strict" in refresh and "Path=/api/v1/auth" in refresh
    assert "HttpOnly" not in csrf  # readable by the SPA so it can echo the header
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in r.headers["content-security-policy"]


def test_refresh_rotation_and_reuse_detection(make_user):
    user = make_user(None)
    first_refresh = user.client.cookies.get("mc_refresh")
    rotated = user.post("/api/v1/auth/refresh")
    assert rotated.status_code == 200
    second_refresh = user.client.cookies.get("mc_refresh")
    assert second_refresh and second_refresh != first_refresh
    assert user.get("/api/v1/auth/me").status_code == 200
    # Replaying the already-used token is treated as theft: the whole session dies.
    user.client.cookies.set("mc_refresh", first_refresh, path="/api/v1/auth")
    reuse = user.post("/api/v1/auth/refresh")
    assert reuse.status_code == 401
    user.client.cookies.set("mc_refresh", second_refresh, path="/api/v1/auth")
    assert user.post("/api/v1/auth/refresh").status_code == 401
    assert user.get("/api/v1/auth/me").status_code == 401


def test_csrf_and_origin_protection(make_user):
    user = make_user("Csrf Org")
    no_token = user.client.post(f"{user.org}/couriers", json={"full_name": "X"},
                                headers={"X-CSRF-Token": "forged"})
    assert no_token.status_code == 403 and no_token.json()["error"]["code"] == "csrf_failed"
    missing = user.client.patch("/api/v1/auth/me", json={"full_name": "X"})
    assert missing.status_code == 403
    cross_site = user.post(f"{user.org}/couriers", {"full_name": "X"}, headers={"Origin": "https://evil.example"})
    assert cross_site.status_code == 403 and cross_site.json()["error"]["code"] == "cross_site_request"
    fetch_meta = user.post(f"{user.org}/couriers", {"full_name": "X"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert fetch_meta.status_code == 403
    same_origin = user.post(f"{user.org}/couriers", {"full_name": "Valid"}, headers={"Origin": "http://testserver"})
    assert same_origin.status_code == 201


def test_unauthenticated_requests_are_rejected(app, make_user):
    owner = make_user("Locked Org")
    anon = ApiUser(app)
    for method, path in [("GET", "/api/v1/auth/me"), ("GET", "/api/v1/organizations"),
                         ("GET", f"{owner.org}/shipments"), ("POST", f"{owner.org}/shipments"),
                         ("GET", f"{owner.org}/couriers"), ("GET", f"{owner.org}/dispatches"),
                         ("GET", "/api/state"), ("GET", "/api/v1/state"), ("POST", "/api/optimise"),
                         ("GET", "/api/export/parcels.csv")]:
        r = anon.request(method, path, json={} if method == "POST" else None,
                         headers={"X-Organization-Id": owner.org_id})
        assert r.status_code == 401, (method, path, r.status_code)
    # Stateless learning demos and health checks remain public.
    assert anon.get("/api/learn/content").status_code == 200
    assert anon.get("/api/v1/health/live").status_code == 200


def test_password_change_revokes_other_sessions(make_user, app):
    user = make_user(None)
    other_device = ApiUser(app)
    assert other_device.login(user.email, PASSWORD).status_code == 200
    bad = user.post("/api/v1/auth/password/change", {"current_password": "nope nope nope", "new_password": "x"})
    assert bad.status_code == 400
    changed = user.post("/api/v1/auth/password/change", {"current_password": PASSWORD,
                                                         "new_password": "a brand new passphrase 7"})
    assert changed.status_code == 200
    assert user.get("/api/v1/auth/me").status_code == 200
    assert other_device.get("/api/v1/auth/me").status_code == 401
    assert ApiUser(app).login(user.email, "a brand new passphrase 7").status_code == 200


def test_password_reset_flow_single_use_token(make_user, app, mailer):
    user = make_user(None)
    anon = ApiUser(app)
    unknown = anon.post("/api/v1/auth/password/forgot", {"email": _email()})
    known = anon.post("/api/v1/auth/password/forgot", {"email": user.email})
    assert unknown.status_code == known.status_code == 202
    assert unknown.json()["message"] == known.json()["message"]
    message = [m for m in mailer.outbox if m.to == user.email and "Reset" in m.subject][-1]
    token = message.body.split("token=")[1].split()[0]
    weak = anon.post("/api/v1/auth/password/reset", {"token": token, "new_password": "short"})
    assert weak.status_code == 422
    done = anon.post("/api/v1/auth/password/reset", {"token": token, "new_password": "reset passphrase 2026"})
    assert done.status_code == 200
    reuse = anon.post("/api/v1/auth/password/reset", {"token": token, "new_password": "another passphrase 99"})
    assert reuse.status_code == 400
    assert user.get("/api/v1/auth/me").status_code == 401  # existing sessions revoked
    assert ApiUser(app).login(user.email, "reset passphrase 2026").status_code == 200


def test_email_verification(make_user, mailer):
    user = make_user(None)
    assert user.me["user"]["email_verified"] is False
    message = [m for m in mailer.outbox if m.to == user.email and "Verify" in m.subject][-1]
    token = message.body.split("token=")[1].split()[0]
    assert user.post("/api/v1/auth/email/verify", {"token": token}).status_code == 200
    assert user.refresh_me()["user"]["email_verified"] is True


def test_email_workflows_report_unconfigured_delivery(database_url):
    from app.core.settings import AppSettings
    from app.main import create_app
    application = create_app(settings=AppSettings(environment="test", database_url=database_url))
    try:
        anon = ApiUser(application)
        r = anon.post("/api/v1/auth/password/forgot", {"email": _email()})
        assert r.status_code == 202 and r.json()["email_delivery"] == "not_configured"
    finally:
        application.state.database_engine.dispose()


def test_login_rate_limit(make_user, app):
    user = make_user(None)
    attacker = ApiUser(app)
    codes = [attacker.post("/api/v1/auth/login", {"email": user.email, "password": f"guess {i} xxxxxxx"}).status_code
             for i in range(12)]
    assert codes[:10] == [401] * 10
    assert codes[-1] == 429


def test_secrets_never_leak_into_responses_or_logs(make_user, app, caplog):
    caplog.set_level(logging.DEBUG)
    user = make_user("Leak Check")
    login = ApiUser(app).login(user.email, PASSWORD)
    bodies = json.dumps([user.me, login.json(), user.get(f"{user.org}/members").json(),
                         user.get(f"{user.org}/audit-events").json()])
    for forbidden in (PASSWORD, "password_hash", "$argon2", "token_hash"):
        assert forbidden not in bodies
    logs = caplog.text
    assert PASSWORD not in logs and "$argon2" not in logs
    assert user.client.cookies.get("mc_refresh") not in logs
    # Stored credential is an Argon2id hash.
    from app.db.identity import User
    with app.state.services.sessions() as session:
        stored = session.scalar(select(User.password_hash).where(User.email == user.email))
    assert stored.startswith("$argon2id$")


@pytest.mark.parametrize("value,expected", [("short", "at least 12"), ("aaaaaaaaaaaaaaaa", "repetitive")])
def test_password_policy_unit(value, expected):
    from app.core.security import validate_password_strength
    assert expected in validate_password_strength(value)


def test_legacy_planner_writes_require_csrf_and_same_origin(make_user):
    user = make_user("Planner Csrf Org")
    headers = {"X-Organization-Id": user.org_id}
    forged = user.client.post("/api/reset", json={}, headers={**headers, "X-CSRF-Token": "forged"})
    assert forged.status_code == 403 and forged.json()["error"]["code"] == "csrf_failed"
    cross = user.post("/api/reset", headers={"Origin": "https://evil.example"})
    assert cross.status_code == 403
    assert user.post("/api/reset").status_code == 200
    assert user.client.get("/api/state", headers=headers).status_code == 200  # reads need no CSRF token
