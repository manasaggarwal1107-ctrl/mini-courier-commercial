"""Remediation A: explicit API-key authorization contract (fail closed)."""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from starlette.testclient import TestClient

from api_support import shipment_payload
from app.api.framework import RouteDeclarationError, endpoint, utcnow
from app.api.routes import build_routes
from app.core.permissions import Permission as P
from app.db.platform import ApiKey
from app.db.tenancy import tenant_sessionmaker


def _key(user, scopes):
    r = user.post(f"{user.org}/api-keys", {"name": "test key", "scopes": list(scopes)})
    assert r.status_code == 201, r.text
    return r.json()


def _api(app, secret):
    c = TestClient(app)
    c.headers["Authorization"] = f"Bearer {secret}"
    return c


# ------------------------------------------------------------- the contract
def test_every_tenant_route_has_an_explicit_authorization_decision():
    routes = [r for r in build_routes(lambda: None) if getattr(r, "authz", None)]
    tenant = [r for r in routes if r.authz["tenant"]]
    assert tenant, "route metadata missing"
    for r in tenant:
        assert r.authz["permission"] or r.authz["any_member"], f"{r.methods} {r.path}"
    for r in routes:
        if r.authz["api_keys"]:
            assert r.authz["tenant"] and r.authz["permission"], f"{r.path}"
    api = {(sorted(r.methods - {"HEAD"})[0], r.path) for r in routes if r.authz["api_keys"]}
    # API keys can never reach administration, identity, finance writes, integrations or AI.
    for method, path in api:
        for forbidden in ("/members", "/invitations", "/api-keys", "/webhooks", "/subscription", "/support-access",
                          "/requests", "/data-export", "/leave", "/insights", "/invoices", "/payments", "/audit"):
            assert forbidden not in path, (method, path)
    any_member = [r.path for r in tenant if r.authz["any_member"]]
    assert any_member == ["/api/v1/organizations/{org_id}/leave"]


def test_route_declarations_fail_closed_at_build_time():
    def handler(ctx):
        return {}
    with pytest.raises(RouteDeclarationError):
        endpoint(lambda: None, "/x/{org_id}", ["POST"], handler, tenant=True)                    # no decision
    with pytest.raises(RouteDeclarationError):
        endpoint(lambda: None, "/x/{org_id}", ["POST"], handler, tenant=True, any_member=True, api_keys=True)
    with pytest.raises(RouteDeclarationError):
        endpoint(lambda: None, "/x", ["GET"], handler, api_keys=True, permission=P.SHIPMENTS_VIEW)  # not tenant
    with pytest.raises(RouteDeclarationError):
        endpoint(lambda: None, "/x/{org_id}", ["GET"], handler, tenant=True, permission=P.SHIPMENTS_VIEW,
                 any_member=True)


# ------------------------------------------------------------- runtime
def test_scoped_key_allowed_and_unscoped_key_denied(make_user, app):
    owner = make_user("AK Scope Org")
    s = owner.create_shipment()
    reader = _api(app, _key(owner, ["shipments:read"])["secret"])
    writer = _api(app, _key(owner, ["shipments:write"])["secret"])
    dispatch_only = _api(app, _key(owner, ["dispatch:read"])["secret"])
    assert reader.get(f"{owner.org}/shipments/{s['id']}").status_code == 200
    assert reader.post(f"{owner.org}/shipments", json=shipment_payload()).status_code == 403      # scope
    assert writer.post(f"{owner.org}/shipments", json=shipment_payload()).status_code == 201
    assert dispatch_only.get(f"{owner.org}/shipments").status_code == 403                         # wrong scope
    assert dispatch_only.get(f"{owner.org}/dispatches").status_code == 200


def test_leave_and_other_sensitive_endpoints_reject_every_api_key(make_user, app):
    owner = make_user("AK Leave Org")
    admin = make_user(None)
    owner.invite_and_join(admin, "admin")
    full = _api(app, _key(admin, ["shipments:read", "shipments:write", "tracking:read", "dispatch:read",
                                  "analytics:read"])["secret"])
    org = owner.org
    probes = [("POST", f"{org}/leave", {}), ("GET", f"{org}/members", None),
              ("POST", f"{org}/invitations", {"email": "x@example.com", "role": "viewer"}),
              ("POST", f"{org}/api-keys", {"name": "x", "scopes": ["shipments:read"]}),
              ("POST", f"{org}/webhooks", {"url": "https://example.com/h", "events": ["shipment.created"]}),
              ("POST", f"{org}/subscription/plan", {"plan_code": "business"}), ("GET", f"{org}/data-export", None),
              ("POST", f"{org}/support-access", {"reason": "abcdef", "hours": 1}), ("GET", f"{org}/audit-events", None),
              ("POST", f"{org}/insights/questions", {"question": "how many delivered today"}),
              ("GET", f"{org}/invoices", None), ("PATCH", org, {"name": "Renamed"})]
    for method, path, body in probes:
        r = full.request(method, path, json=body)
        assert r.status_code == 403 and r.json()["error"]["code"] == "api_key_not_allowed", (method, path, r.text)
    members = owner.get(f"{org}/members").json()["items"]
    assert any(m["user"]["email"] == admin.email and m["status"] == "active" for m in members)   # did not leave
    assert owner.get(org).json()["organization"]["name"] != "Renamed"


def test_expired_revoked_and_cross_tenant_keys(make_user, app):
    owner, other = make_user("AK Exp Org"), make_user("AK Other Org")
    foreign = other.create_shipment()
    expired = _key(owner, ["shipments:read"])
    with tenant_sessionmaker(app.state.services.sessions, uuid.UUID(owner.org_id)).begin() as db:
        db.get(ApiKey, uuid.UUID(expired["id"])).expires_at = utcnow() - timedelta(minutes=1)
    assert _api(app, expired["secret"]).get(f"{owner.org}/shipments").status_code == 401
    revoked = _key(owner, ["shipments:read"])
    owner.delete(f"{owner.org}/api-keys/{revoked['id']}")
    assert _api(app, revoked["secret"]).get(f"{owner.org}/shipments").status_code == 401
    live = _api(app, _key(owner, ["shipments:read"])["secret"])
    assert live.get(f"{other.org}/shipments/{foreign['id']}").status_code == 404
    assert live.get(f"{owner.org}/shipments/{foreign['id']}").status_code == 404


def test_session_behaviour_is_unchanged(make_user):
    owner = make_user("AK Session Org")
    viewer = make_user(None)
    owner.invite_and_join(viewer, "viewer")
    assert viewer.post(f"{owner.org}/leave", {}).status_code == 200            # any member may leave by session
    assert owner.post(f"{owner.org}/leave", {}).status_code == 409             # last owner still protected
    assert owner.get(f"{owner.org}/members").status_code == 200


def test_api_key_last_used_only_for_allowed_requests(make_user, app):
    owner = make_user("AK LastUsed Org")
    key = _key(owner, ["shipments:read"])
    api = _api(app, key["secret"])
    assert api.get(f"{owner.org}/members").status_code == 403                       # refused route
    listed = next(k for k in owner.get(f"{owner.org}/api-keys").json()["items"] if k["id"] == key["id"])
    assert listed["last_used_at"] is None
    assert api.get(f"{owner.org}/shipments").status_code == 200                     # allowed route
    listed = next(k for k in owner.get(f"{owner.org}/api-keys").json()["items"] if k["id"] == key["id"])
    assert listed["last_used_at"] is not None
