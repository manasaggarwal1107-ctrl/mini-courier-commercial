"""Phase 14: API keys (scoped, tenant-bound, metered) and signed, idempotent webhooks."""
from __future__ import annotations

import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from starlette.testclient import TestClient

from app.services import integrations
from app.services.email import CapturingMailer
from app.services.jobs import run_once


def _key(owner, scopes=("shipments:read",)):
    r = owner.post(f"{owner.org}/api-keys", {"name": "ERP sync", "scopes": list(scopes)})
    assert r.status_code == 201, r.text
    return r.json()


def _bearer(app, secret):
    client = TestClient(app)
    client.headers["Authorization"] = f"Bearer {secret}"
    return client


def test_api_key_is_shown_once_hashed_and_scoped(make_user, app):
    owner = make_user("API Org")
    shipment = owner.create_shipment()
    key = _key(owner)
    assert key["secret"].startswith("mck_") and key["prefix"] == key["secret"][:12]
    listed = owner.get(f"{owner.org}/api-keys").json()["items"]
    assert "secret" not in listed[0] and "key_hash" not in listed[0]
    api = _bearer(app, key["secret"])
    assert api.get(f"{owner.org}/shipments/{shipment['id']}").status_code == 200
    # read scope cannot write, and keys cannot reach non-tenant or identity endpoints
    assert api.post(f"{owner.org}/shipments", json={}).status_code == 403
    assert api.get("/api/v1/auth/me").status_code == 401
    assert api.get(f"{owner.org}/members").status_code == 403
    assert api.post(f"{owner.org}/api-keys", json={"name": "x", "scopes": ["shipments:read"]}).status_code == 403


def test_api_key_cannot_cross_tenants_and_dies_with_its_creator(make_user, app):
    owner, other = make_user("API Tenant A"), make_user("API Tenant B")
    foreign = other.create_shipment()
    admin = make_user(None)
    owner.invite_and_join(admin, "admin")
    key = _key(admin, ("shipments:read", "shipments:write"))
    api = _bearer(app, key["secret"])
    assert api.get(f"{other.org}/shipments/{foreign['id']}").status_code == 404
    assert api.get(f"{other.org}/shipments").status_code == 404
    assert api.get(f"{owner.org}/shipments").status_code == 200
    members = owner.get(f"{owner.org}/members").json()["items"]
    admin_member = next(m for m in members if m["user"]["email"] == admin.email)
    assert owner.delete(f"{owner.org}/members/{admin_member['membership_id']}").status_code == 200
    assert api.get(f"{owner.org}/shipments").status_code == 404           # membership revoked -> key useless


def test_revoked_and_unknown_keys_are_rejected_and_usage_is_metered(make_user, app):
    owner = make_user("API Revoke Org")
    key = _key(owner)
    api = _bearer(app, key["secret"])
    for _ in range(3):
        assert api.get(f"{owner.org}/shipments").status_code == 200
    usage = {u["limit"]: u for u in owner.get(f"{owner.org}/subscription").json()["usage"]}
    assert usage["api_requests_per_day"]["used"] == 3
    assert owner.delete(f"{owner.org}/api-keys/{key['id']}").status_code == 200
    assert api.get(f"{owner.org}/shipments").status_code == 401
    assert _bearer(app, "mck_" + "x" * 43).get(f"{owner.org}/shipments").status_code == 401


def test_api_access_requires_plan_feature(make_user, app):
    owner = make_user("API Plan Org")
    key = _key(owner)
    assert owner.post(f"{owner.org}/subscription/plan", {"plan_code": "starter"}).status_code == 200
    assert _bearer(app, key["secret"]).get(f"{owner.org}/shipments").status_code == 402
    assert owner.post(f"{owner.org}/api-keys", {"name": "x", "scopes": ["shipments:read"]}).status_code == 402


# ----------------------------------------------------------------- webhooks
class _Receiver(BaseHTTPRequestHandler):
    received: list = []
    fail_first = 0

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        cls = type(self)
        if cls.fail_first > 0:
            cls.fail_first -= 1
            self.send_response(500)
            self.end_headers()
            return
        cls.received.append((dict(self.headers), body))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def receiver():
    _Receiver.received, _Receiver.fail_first = [], 0
    server = HTTPServer(("127.0.0.1", 0), _Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/hook", _Receiver
    server.shutdown()


def _drain(app, rounds=3):
    from datetime import timedelta
    from app.api.framework import utcnow
    from app.db.customers import BackgroundJob
    from sqlalchemy import update
    for _ in range(rounds):
        run_once(app.state.services.sessions, CapturingMailer())


def test_webhooks_are_signed_versioned_minimal_and_retried(make_user, app, receiver):
    url, rec = receiver
    owner = make_user("Hook Org")
    created = owner.post(f"{owner.org}/webhooks", {"url": url, "events": ["shipment.created"]})
    assert created.status_code == 201, created.text
    hook = created.json()
    secret = hook["signing_secret"]
    assert secret.startswith("whsec_")
    rec.fail_first = 1                                       # first attempt fails -> retried
    owner.create_shipment()
    run_once(app.state.services.sessions, CapturingMailer())
    deliveries = owner.get(f"{owner.org}/webhooks/{hook['id']}/deliveries").json()["items"]
    assert deliveries and deliveries[0]["status"] == "failed" and deliveries[0]["response_status"] == 500
    from app.db.customers import BackgroundJob
    from app.db.tenancy import tenant_sessionmaker
    from app.api.framework import utcnow
    from sqlalchemy import select
    with tenant_sessionmaker(app.state.services.sessions, uuid.UUID(owner.org_id)).begin() as db:
        for job in db.scalars(select(BackgroundJob).where(BackgroundJob.job_type == "webhook_delivery",
                                                         BackgroundJob.status == "queued")):
            job.run_after = utcnow()
    run_once(app.state.services.sessions, CapturingMailer())
    assert len(rec.received) == 1
    headers, body = rec.received[0]
    assert integrations.verify_signature(secret, body, headers["Courier-Signature"])
    assert not integrations.verify_signature(secret, body + b" ", headers["Courier-Signature"])
    assert not integrations.verify_signature(secret, body, headers["Courier-Signature"], now=time.time() + 3600)
    event = json.loads(body)
    assert event["type"] == "shipment.created" and event["version"] == 1 and headers["Courier-Event-Id"] == event["id"]
    flat = json.dumps(event).lower()
    for pii in ("sender", "recipient", "phone", "email", "line1", "contact"):
        assert pii not in flat
    statuses = [d["status"] for d in owner.get(f"{owner.org}/webhooks/{hook['id']}/deliveries").json()["items"]]
    assert sorted(statuses) == ["failed", "succeeded"]


def test_webhook_secret_rotation_and_ssrf_guard(make_user, app):
    owner = make_user("Hook Guard Org")
    for bad in ("ftp://example.com/x", "http://example.com/hook", "https://user:pw@example.com/x"):
        assert owner.post(f"{owner.org}/webhooks", {"url": bad, "events": ["shipment.created"]}).status_code == 422
    hook = owner.post(f"{owner.org}/webhooks", {"url": "https://example.com/hook", "events": ["shipment.created"]}).json()
    rotated = owner.post(f"{owner.org}/webhooks/{hook['id']}/rotate-secret", {}).json()
    assert rotated["signing_secret"] != hook["signing_secret"] and rotated["secret_generation"] == 2
    with pytest.raises(Exception):
        integrations._validate_url("https://127.0.0.1/x", "production", resolve=True)
    with pytest.raises(Exception):
        integrations._validate_url("http://localhost/x", "production", resolve=False)
    other = make_user("Hook Other Org")
    assert other.get(f"{other.org}/webhooks/{hook['id']}/deliveries").status_code == 404
    assert other.post(f"{other.org}/webhooks/{hook['id']}/rotate-secret", {}).status_code == 404


def test_webhook_events_are_not_emitted_to_other_tenants(make_user, app, receiver):
    url, rec = receiver
    a, b = make_user("Hook Iso A"), make_user("Hook Iso B")
    assert a.post(f"{a.org}/webhooks", {"url": url, "events": ["shipment.created"]}).status_code == 201
    b.create_shipment()
    run_once(app.state.services.sessions, CapturingMailer())
    assert rec.received == []
