"""Remediation E: downgrades, suspension and rollover never destroy data and never race."""
from __future__ import annotations

import json
import threading
import uuid
from datetime import timedelta

import pytest

from api_support import ApiUser
from app.api.framework import utcnow
from app.db.identity import AuditEvent
from app.db.platform import Plan, Subscription
from app.db.tenancy import tenant_sessionmaker
from sqlalchemy import select


def _sub(app, org_id):
    with tenant_sessionmaker(app.state.services.sessions, uuid.UUID(org_id))() as db:
        sub = db.scalar(select(Subscription).where(Subscription.organization_id == uuid.UUID(org_id)))
        return sub, db.get(Plan, sub.plan_id).code


def _set(app, org_id, **values):
    with tenant_sessionmaker(app.state.services.sessions, uuid.UUID(org_id)).begin() as db:
        sub = db.scalar(select(Subscription).where(Subscription.organization_id == uuid.UUID(org_id)))
        for k, v in values.items():
            setattr(sub, k, v)


def _couriers(owner, n):
    return [owner.create_courier(full_name=f"Courier {i}") for i in range(n)]


def test_permitted_downgrade_and_rejected_downgrade_with_actionable_details(make_user):
    owner = make_user("Down Org")
    assert owner.post(f"{owner.org}/subscription/plan", {"plan_code": "business"}).json()["result"] == "applied"
    _couriers(owner, 11)                                                     # Starter allows 10 couriers
    r = owner.post(f"{owner.org}/subscription/plan", {"plan_code": "starter"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "downgrade_exceeds_limits"
    detail = r.json()["error"]["details"]["exceeded"]
    assert detail == [{"limit": "couriers", "allowed": 10, "current": 11, "reduce_by": 1}]
    assert owner.get(f"{owner.org}/couriers").json()["pagination"]["total"] == 11      # nothing deleted
    ok = owner.post(f"{owner.org}/subscription/plan", {"plan_code": "professional"}).json()  # 50 couriers: fits
    assert ok["result"] == "scheduled_at_period_end"


def test_downgrade_allowed_after_records_are_deliberately_reduced(make_user, app):
    owner = make_user("Reduce Org")
    owner.post(f"{owner.org}/subscription/plan", {"plan_code": "business"})
    members = [make_user(None) for _ in range(5)]
    for m in members:
        _set(app, owner.org_id, status="active")
        owner.invite_and_join(m, "viewer")                                   # 6 users; Starter allows 5
    assert owner.post(f"{owner.org}/subscription/plan", {"plan_code": "starter"}).status_code == 409
    mid = next(x for x in owner.get(f"{owner.org}/members").json()["items"] if x["user"]["email"] == members[0].email)
    assert owner.delete(f"{owner.org}/members/{mid['membership_id']}").status_code == 200
    assert owner.post(f"{owner.org}/subscription/plan", {"plan_code": "starter"}).json()["result"] == "scheduled_at_period_end"


def test_rollover_applies_downgrade_only_if_records_still_fit(make_user, app):
    owner = make_user("Rollover Org")
    owner.post(f"{owner.org}/subscription/plan", {"plan_code": "business"})
    owner.post(f"{owner.org}/subscription/plan", {"plan_code": "starter"})   # scheduled while it fits
    _couriers(owner, 11)                                                     # then usage grows past Starter
    _set(app, owner.org_id, current_period_end=utcnow() - timedelta(seconds=1))
    view = owner.get(f"{owner.org}/subscription").json()                     # lazy rollover runs here
    assert view["plan"]["code"] == "business" and view["pending_plan"] == "starter"
    assert owner.get(f"{owner.org}/couriers").json()["pagination"]["total"] == 11
    with app.state.services.sessions() as db:
        actions = [e.action for e in db.scalars(select(AuditEvent).where(AuditEvent.organization_id == uuid.UUID(owner.org_id)))]
    assert "subscription.downgrade_blocked" in actions


def test_rollover_renews_and_applies_a_fitting_downgrade(make_user, app):
    owner = make_user("Renew Org")
    owner.post(f"{owner.org}/subscription/plan", {"plan_code": "business"})
    owner.post(f"{owner.org}/subscription/plan", {"plan_code": "starter"})
    _set(app, owner.org_id, current_period_end=utcnow() - timedelta(seconds=1))
    view = owner.get(f"{owner.org}/subscription").json()
    assert view["plan"]["code"] == "starter" and view["pending_plan"] is None and view["effective_status"] == "active"


def test_suspended_or_past_due_cannot_reactivate_by_choosing_a_plan(make_user, app):
    owner = make_user("Suspended Plan Org")
    s = owner.create_shipment()
    for status in ("suspended", "past_due"):
        _set(app, owner.org_id, status=status, past_due_since=utcnow() - timedelta(days=30))
        r = owner.post(f"{owner.org}/subscription/plan", {"plan_code": "professional"})
        assert r.status_code == 409 and r.json()["error"]["code"] == "subscription_requires_payment"
        assert _sub(app, owner.org_id)[0].status == status
        assert owner.get(f"{owner.org}/shipments/{s['id']}").status_code == 200        # still readable
        assert json.loads(owner.get(f"{owner.org}/data-export").content)["shipments"][0]["id"] == s["id"]


def test_grace_period_and_cancellation_preserve_records(make_user, app):
    owner = make_user("Grace Org")
    owner.post(f"{owner.org}/subscription/plan", {"plan_code": "professional"})
    s = owner.create_shipment()
    owner.post(f"{owner.org}/subscription/cancel", {})
    _set(app, owner.org_id, current_period_end=utcnow() - timedelta(seconds=1))
    view = owner.get(f"{owner.org}/subscription").json()
    assert view["status"] == "cancelled" and view["writes_allowed"] is False
    assert owner.get(f"{owner.org}/shipments/{s['id']}").status_code == 200
    assert owner.get(f"{owner.org}/data-export").status_code == 200
    assert owner.post(f"{owner.org}/shipments", {}).status_code == 402
    assert owner.post(f"{owner.org}/subscription/plan", {"plan_code": "professional"}).json()["result"] == "applied"


def test_concurrent_plan_changes_are_serialised(make_user, app, is_postgres):
    if not is_postgres:
        pytest.skip("row locks are verified on PostgreSQL (SQLite serialises writers)")
    owner = make_user("Concurrent Plan Org")
    owner.post(f"{owner.org}/subscription/plan", {"plan_code": "business"})
    start_version = _sub(app, owner.org_id)[0].version
    clients = []
    for _ in range(4):
        c = ApiUser(app)
        c.login(owner.email, owner.password)
        c.org_id = owner.org_id
        clients.append(c)
    codes, lock = [], threading.Lock()

    def worker(c, plan):
        r = c.post(f"{owner.org}/subscription/plan", {"plan_code": plan})
        with lock:
            codes.append(r.status_code)
    threads = [threading.Thread(target=worker, args=(c, p)) for c, p in zip(clients, ["starter", "professional", "starter", "enterprise"])]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    sub, plan = _sub(app, owner.org_id)
    assert codes.count(200) == 4
    assert sub.version == start_version + 4                                       # no lost update
    assert plan in {"business", "enterprise"}                                    # downgrades never applied immediately
    if sub.pending_plan_id is not None:                                           # a pending plan is a real downgrade
        with tenant_sessionmaker(app.state.services.sessions, uuid.UUID(owner.org_id))() as db:
            assert db.get(Plan, sub.pending_plan_id).sort_order < db.get(Plan, sub.plan_id).sort_order
