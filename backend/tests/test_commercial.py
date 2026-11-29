"""Phase 15: plans, trial, entitlements, limits, metering idempotency, suspension, billing webhooks, admin."""
from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest
from starlette.testclient import TestClient

from app.api.framework import utcnow
from app.db.platform import Subscription
from app.db.tenancy import tenant_sessionmaker
from app.services.commercial import SandboxBillingProvider, apply_period_rollover


def _sub(app, org_id):
    return tenant_sessionmaker(app.state.services.sessions, uuid.UUID(org_id))


def _set(app, org_id, **values):
    with _sub(app, org_id).begin() as db:
        sub = db.query(Subscription).filter_by(organization_id=uuid.UUID(org_id)).one()
        for k, v in values.items():
            setattr(sub, k, v)


def test_new_organizations_start_a_trial_with_concept_plans(make_user):
    owner = make_user("Trial Org")
    view = owner.get(f"{owner.org}/subscription").json()
    assert view["plan"]["code"] == "trial" and view["status"] == "trialing" and view["writes_allowed"]
    assert view["trial_ends_at"] and "No live payment gateway" in view["payment_note"]
    plans = owner.get("/api/v1/plans").json()["items"]
    assert [p["code"] for p in plans] == ["starter", "professional", "business", "enterprise"]
    assert all(p["monthly_price_minor"] is None and p["price_status"] == "draft" for p in plans)


def test_expired_trial_blocks_new_work_but_never_history(make_user, app):
    owner = make_user("Expired Org")
    s = owner.create_shipment()
    _set(app, owner.org_id, trial_ends_at=utcnow() - timedelta(minutes=1))
    blocked = owner.post(f"{owner.org}/shipments", {})
    assert blocked.status_code == 402 and blocked.json()["error"]["code"] == "subscription_inactive"
    assert blocked.json()["error"]["details"]["read_access"] is True
    assert owner.get(f"{owner.org}/shipments/{s['id']}").status_code == 200          # history readable
    assert owner.get(f"{owner.org}/shipments").status_code == 200
    assert owner.get(f"{owner.org}/data-export").status_code == 200                   # export still works
    assert owner.post(f"{owner.org}/subscription/plan", {"plan_code": "professional"}).json()["result"] == "applied"
    assert owner.create_shipment()["status"]                                          # writes back after upgrade


def test_suspension_grace_and_cancellation(make_user, app):
    owner = make_user("Suspend Org")
    _set(app, owner.org_id, status="past_due", past_due_since=utcnow() - timedelta(days=3))
    assert owner.get(f"{owner.org}/subscription").json()["effective_status"] == "past_due"
    owner.create_shipment()                                                           # inside grace period
    _set(app, owner.org_id, past_due_since=utcnow() - timedelta(days=30))
    assert owner.get(f"{owner.org}/subscription").json()["effective_status"] == "grace_expired"
    assert owner.post(f"{owner.org}/couriers", {"full_name": "X"}).status_code == 402
    _set(app, owner.org_id, status="suspended")
    assert owner.post(f"{owner.org}/shipments", {}).status_code == 402
    assert owner.get(f"{owner.org}/subscription").status_code == 200


def test_plan_limits_are_enforced_server_side_with_warnings(make_user, app):
    owner = make_user("Limit Org")
    from app.db.platform import Plan
    with _sub(app, owner.org_id).begin() as db:
        sub = db.query(Subscription).filter_by(organization_id=uuid.UUID(owner.org_id)).one()
        plan = db.get(Plan, sub.plan_id)
        trial_limits = dict(plan.limits)
    assert trial_limits["couriers"] == 10
    # use a dedicated test plan to keep the shared catalogue untouched
    with app.state.services.sessions.begin() as db:
        test_plan = Plan(code=f"t{uuid.uuid4().hex[:8]}", name="Tiny", limits={"shipments_per_month": 2, "couriers": 1},
                         features={"analytics": True}, public=False, sort_order=9, currency="USD", price_status="draft",
                         support_level="none")
        db.add(test_plan)
        db.flush()
        plan_id = test_plan.id
    _set(app, owner.org_id, plan_id=plan_id, status="active")
    owner.create_shipment()
    usage = lambda: {u["limit"]: u for u in owner.get(f"{owner.org}/subscription").json()["usage"]}  # noqa: E731
    assert not usage()["shipments_per_month"]["warning"]                              # 1/2 = 50 %
    owner.create_shipment()
    assert usage()["shipments_per_month"]["warning"] and usage()["shipments_per_month"]["exceeded"]
    from api_support import shipment_payload
    over = owner.post(f"{owner.org}/shipments", shipment_payload())
    assert over.status_code == 402 and over.json()["error"]["code"] == "plan_limit_reached"
    assert owner.post(f"{owner.org}/couriers", {"full_name": "One"}).status_code == 201
    assert owner.post(f"{owner.org}/couriers", {"full_name": "Two"}).status_code == 402
    assert owner.post(f"{owner.org}/route-plans", {}).status_code == 402            # advanced_routing not in plan


def test_metering_is_idempotent_for_replayed_requests(make_user, app):
    owner = make_user("Meter Org")
    portal_free = owner.create_shipment()
    from app.services.commercial import record_usage, usage_total
    with _sub(app, owner.org_id).begin() as db:
        record_usage(db, uuid.UUID(owner.org_id), "shipments", f"shipment:{portal_free['id']}")   # a retry
        month = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        assert usage_total(db, uuid.UUID(owner.org_id), "shipments", month) == 1


def test_downgrade_waits_for_period_end_and_checks_usage(make_user, app):
    owner = make_user("Downgrade Org")
    assert owner.post(f"{owner.org}/subscription/plan", {"plan_code": "business"}).json()["result"] == "applied"
    r = owner.post(f"{owner.org}/subscription/plan", {"plan_code": "starter"}).json()
    assert r["result"] == "scheduled_at_period_end" and r["subscription"]["pending_plan"] == "starter"
    assert r["subscription"]["plan"]["code"] == "business"
    with _sub(app, owner.org_id).begin() as db:
        sub = db.query(Subscription).filter_by(organization_id=uuid.UUID(owner.org_id)).one()
        sub.current_period_end = utcnow() - timedelta(seconds=1)
        assert apply_period_rollover(db, sub) == "renewed"
    assert owner.get(f"{owner.org}/subscription").json()["plan"]["code"] == "starter"


def test_subscription_management_is_permission_controlled(make_user):
    owner = make_user("Sub Perm Org")
    dispatcher, finance = make_user(None), make_user(None)
    owner.invite_and_join(dispatcher, "dispatcher")
    owner.invite_and_join(finance, "finance_manager")
    assert dispatcher.get(f"{owner.org}/subscription").status_code == 403
    assert finance.get(f"{owner.org}/subscription").status_code == 200
    assert finance.post(f"{owner.org}/subscription/plan", {"plan_code": "business"}).status_code == 403
    assert finance.post(f"{owner.org}/requests", {"request_type": "account_closure"}).status_code == 403


def test_billing_webhook_is_verified_and_idempotent(make_user, app, monkeypatch):
    secret = "s" * 40
    monkeypatch.setenv("COURIER_BILLING_SANDBOX_SECRET", secret)
    owner = make_user("Billing Hook Org")
    client = TestClient(app)
    event = json.dumps({"id": f"evt_{uuid.uuid4().hex}", "type": "invoice.payment_failed",
                        "organization_id": owner.org_id}).encode()
    ts, sig = SandboxBillingProvider(secret).sign(event)
    bad = client.post("/api/v1/webhooks/billing/sandbox", content=event, headers={
        "Content-Type": "application/json", "X-Billing-Timestamp": ts, "X-Billing-Signature": "0" * 64})
    assert bad.status_code == 401
    ok = client.post("/api/v1/webhooks/billing/sandbox", content=event, headers={
        "Content-Type": "application/json", "X-Billing-Timestamp": ts, "X-Billing-Signature": sig})
    assert ok.status_code == 200 and ok.json()["outcome"] == "status:past_due"
    again = client.post("/api/v1/webhooks/billing/sandbox", content=event, headers={
        "Content-Type": "application/json", "X-Billing-Timestamp": ts, "X-Billing-Signature": sig})
    assert again.json()["duplicate"] is True
    assert owner.get(f"{owner.org}/subscription").json()["status"] == "past_due"
    old_ts, old_sig = SandboxBillingProvider(secret).sign(event, timestamp=int(ts) - 3600)
    assert client.post("/api/v1/webhooks/billing/sandbox", content=event, headers={
        "Content-Type": "application/json", "X-Billing-Timestamp": old_ts,
        "X-Billing-Signature": old_sig}).status_code == 401                         # replay window
    monkeypatch.delenv("COURIER_BILLING_SANDBOX_SECRET")
    assert client.post("/api/v1/webhooks/billing/sandbox", content=event).status_code == 404


def test_platform_admin_sees_aggregates_and_needs_a_grant_for_content(make_user, app):
    from app.db.identity import User
    owner = make_user("Platform Visible Org")
    owner.create_shipment()
    operator = make_user(None)
    with app.state.services.sessions.begin() as db:
        db.query(User).filter_by(email=operator.email).one().is_platform_admin = True
    assert owner.get("/api/v1/platform/overview").status_code == 403
    rows = {o["id"]: o for o in operator.get("/api/v1/platform/overview?limit=200").json()["items"]}
    assert owner.org_id in rows or operator.get("/api/v1/platform/overview").json()["pagination"]["total"] > 0
    support = f"/api/v1/platform/organizations/{owner.org_id}/support/shipments"
    assert operator.get(support).status_code == 403                                 # no grant -> no content
    grant = owner.post(f"{owner.org}/support-access", {"reason": "Investigating ticket 42", "hours": 2}).json()
    listed = operator.get(support)
    assert listed.status_code == 200 and listed.json()["pagination"]["total"] == 1
    assert set(listed.json()["items"][0]) == {"id", "tracking_number", "status", "created_at"}
    audit = owner.get(f"{owner.org}/audit-events").json()["items"]
    assert any(e["action"] == "support_access.used" for e in audit)
    owner.delete(f"{owner.org}/support-access/{grant['id']}")
    assert operator.get(support).status_code == 403
    assert operator.patch(f"/api/v1/platform/organizations/{owner.org_id}/subscription",
                          {"status": "suspended"}).status_code == 200
    assert owner.post(f"{owner.org}/shipments", {}).status_code == 402


def test_account_closure_and_export_requests_are_recorded_not_executed(make_user):
    owner = make_user("Closure Org")
    s = owner.create_shipment()
    r = owner.post(f"{owner.org}/requests", {"request_type": "account_closure", "reason": "moving provider"})
    assert r.status_code == 201 and "Nothing has been deleted" in r.json()["note"]
    assert owner.get(f"{owner.org}/shipments/{s['id']}").status_code == 200
    export = owner.get(f"{owner.org}/data-export")
    assert export.status_code == 200 and json.loads(export.content)["shipments"][0]["id"] == s["id"]
