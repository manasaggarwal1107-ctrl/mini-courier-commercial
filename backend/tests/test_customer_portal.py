"""Phase 08: customer identity, portal authorization, shipment requests, tracking privacy, invoices."""
import uuid
from datetime import date

from sqlalchemy import select

from app.db.tenancy import tenant_sessionmaker
from api_support import EXPRESS_TOTAL, portal_user, setup_billing, shipment_payload, invitation_token


def _org_with_customer(make_user):
    owner = make_user("Portal Org")
    billing = setup_billing(owner)
    return owner, billing, billing["customer"]["id"]


def test_invitation_links_login_to_customer_and_me_reports_it(make_user):
    owner, _, cid = _org_with_customer(make_user)
    person = portal_user(owner, make_user, cid)
    me = person.refresh_me()
    assert me["memberships"] == [] and len(me["customer_accounts"]) == 1
    assert me["customer_accounts"][0]["customer"]["id"] == cid
    detail = owner.get(f"{owner.org}/customers/{cid}").json()
    assert [a["email"] for a in detail["portal_accounts"]] == [person.email]
    # Invitation tokens are single-use and email-bound.
    stranger = make_user(None)
    r = owner.post(f"{owner.org}/customers/{cid}/invitations", {"email": "someone@example.com"})
    token = invitation_token(owner.client.app, r)
    assert stranger.post("/api/v1/portal/invitations/accept", {"token": token}).status_code == 400


def test_customer_has_no_staff_access_and_staff_has_no_portal_access(make_user):
    owner, _, cid = _org_with_customer(make_user)
    person = portal_user(owner, make_user, cid)
    staff_org = f"/api/v1/organizations/{owner.org_id}"
    for path in ("", "/shipments", "/dispatches", "/couriers", "/invoices", "/customers", "/operations/live",
                 "/analytics/operations", "/members"):
        assert person.get(staff_org + path).status_code == 404, path    # not a member -> org not found
    assert person.post(f"{staff_org}/dispatches", {}).status_code == 404
    # A staff owner without a customer account cannot use the portal.
    assert owner.get(f"/api/v1/portal/{owner.org_id}/dashboard").status_code == 404


def test_customer_requests_shipment_and_staff_approves(make_user):
    owner, billing, cid = _org_with_customer(make_user)
    person = portal_user(owner, make_user, cid)
    body = shipment_payload()
    body.pop("submit")
    r = person.post(f"{person.portal}/shipments", body, headers={"Idempotency-Key": "portal-req-0001"})
    assert r.status_code == 201, r.text
    req = r.json()
    assert req["status"] == "requested" and req["status_label"] == "Shipment requested"
    dup = person.post(f"{person.portal}/shipments", body, headers={"Idempotency-Key": "portal-req-0001"})
    assert dup.json()["id"] == req["id"]
    # Mass-assignment of server-owned fields is refused.
    assert person.post(f"{person.portal}/shipments", {**body, "customer_id": cid}).status_code == 422
    assert person.post(f"{person.portal}/shipments", {**body, "status": "created"}).status_code == 422
    staff_view = owner.get(f"{owner.org}/shipments/{req['id']}").json()
    assert staff_view["origin"] == "customer_portal" and staff_view["customer"]["id"] == cid
    assert owner.get(f"{owner.org}/shipments/{req['id']}/charges").json()["items"] == []  # unpriced until approved
    approved = owner.post(f"{owner.org}/shipments/{req['id']}/transitions", {"status": "created"})
    assert approved.status_code == 200 and approved.json()["status"] == "created"
    assert owner.get(f"{owner.org}/shipments/{req['id']}/charges").json()["items"][0]["total_minor"] == EXPRESS_TOTAL
    mine = person.get(f"{person.portal}/shipments").json()
    assert [s["id"] for s in mine["items"]] == [req["id"]]


def test_customer_cancellation_rules(make_user):
    owner, _, cid = _org_with_customer(make_user)
    person = portal_user(owner, make_user, cid)
    body = shipment_payload()
    body.pop("submit")
    requested = person.post(f"{person.portal}/shipments", body).json()
    r = person.post(f"{person.portal}/shipments/{requested['id']}/cancel", {"reason": "Changed my mind"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    booked = owner.create_shipment(customer_id=cid)
    r = person.post(f"{person.portal}/shipments/{booked['id']}/cancel", {"reason": "Not needed"})
    assert r.status_code == 200 and r.json()["status"] == "created" and r.json()["cancellation_requested"]
    assert person.post(f"{person.portal}/shipments/{booked['id']}/cancel", {"reason": "x"}).status_code == 409
    flagged = owner.get(f"{owner.org}/shipments?cancellation_requested=true").json()["items"]
    assert [s["id"] for s in flagged] == [booked["id"]]
    owner.post(f"{owner.org}/shipments/{booked['id']}/transitions", {"status": "picked_up"})
    assert person.get(f"{person.portal}/shipments/{booked['id']}").json()["can_request_cancellation"] is False


def test_customer_to_customer_isolation(make_user):
    owner, billing, cid = _org_with_customer(make_user)
    other_customer = owner.post(f"{owner.org}/customers", {"name": "Other Co", "currency": "INR"}).json()
    alice = portal_user(owner, make_user, cid)
    bob = portal_user(owner, make_user, other_customer["id"])
    alice_shipment = owner.create_shipment(customer_id=cid)
    unowned = owner.create_shipment()
    for path in (f"/shipments/{alice_shipment['id']}", f"/shipments/{unowned['id']}"):
        assert bob.get(bob.portal + path).status_code == 404
    assert bob.post(f"{bob.portal}/shipments/{alice_shipment['id']}/cancel", {"reason": "x"}).status_code == 404
    assert bob.get(f"{bob.portal}/shipments").json()["items"] == []
    assert alice.get(f"{alice.portal}/shipments/{unowned['id']}").status_code == 404
    # Another organization's portal is unreachable even with a valid-looking id.
    other_org = make_user("Other Portal Org")
    assert alice.get(f"/api/v1/portal/{other_org.org_id}/dashboard").status_code == 404


def test_portal_tracking_is_privacy_safe(make_user):
    owner, _, cid = _org_with_customer(make_user)
    person = portal_user(owner, make_user, cid)
    s = owner.create_shipment(customer_id=cid)
    owner.post(f"{owner.org}/shipments/{s['id']}/events", {"event_type": "note", "description": "INTERNAL-NOTE-XYZ"})
    owner.post(f"{owner.org}/shipments/{s['id']}/transitions",
               {"status": "picked_up", "description": "Picked by INTERNAL-COURIER-ABC"})
    detail = person.get(f"{person.portal}/shipments/{s['id']}").json()
    text = str(detail)
    assert "INTERNAL-NOTE-XYZ" not in text and "INTERNAL-COURIER-ABC" not in text
    assert "dispatch" not in detail and "actor_user_id" not in text
    assert [e["label"] for e in detail["events"]][:2] == ["Picked up", "Shipment information received"]
    assert detail["events"][0]["city"] == "Gurugram"


def test_customer_sees_only_issued_own_invoices_and_payments(make_user):
    owner, billing, cid = _org_with_customer(make_user)
    person = portal_user(owner, make_user, cid)
    owner.create_shipment(customer_id=cid)
    draft = owner.post(f"{owner.org}/invoices", {"customer_id": cid, "notes": "INTERNAL INVOICE NOTE"}).json()
    assert person.get(f"{person.portal}/invoices").json()["items"] == []
    assert person.get(f"{person.portal}/invoices/{draft['id']}").status_code == 404
    issued = owner.post(f"{owner.org}/invoices/{draft['id']}/issue").json()
    owner.post(f"{owner.org}/payments", {"customer_id": cid, "method": "upi", "currency": "INR",
                                         "received_on": date.today().isoformat(), "amount_minor": 1000,
                                         "allocations": [{"invoice_id": issued["id"], "amount_minor": 1000}]},
               headers={"Idempotency-Key": "portal-pay-0001"})
    listing = person.get(f"{person.portal}/invoices").json()["items"]
    assert [i["number"] for i in listing] == [issued["number"]]
    detail = person.get(f"{person.portal}/invoices/{issued['id']}").json()
    assert detail["balance_minor"] == EXPRESS_TOTAL - 1000 and "INTERNAL INVOICE NOTE" not in str(detail)
    pdf = person.get(f"{person.portal}/invoices/{issued['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    payments = person.get(f"{person.portal}/payments").json()["items"]
    assert payments[0]["amount_minor"] == 1000 and payments[0]["allocations"][0]["invoice_number"] == issued["number"]
    dash = person.get(f"{person.portal}/dashboard").json()
    assert dash["billing"]["outstanding_invoices"] == 1 and dash["billing"]["outstanding_minor"] == EXPRESS_TOTAL - 1000
    assert dash["counts"]["active"] == 1
    # Another customer of the same organization cannot read it.
    other = owner.post(f"{owner.org}/customers", {"name": "Other", "currency": "INR"}).json()
    bob = portal_user(owner, make_user, other["id"])
    assert bob.get(f"{bob.portal}/invoices/{issued['id']}").status_code == 404
    assert bob.get(f"{bob.portal}/invoices/{issued['id']}/pdf").status_code == 404


def test_account_settings_roles_and_revocation(make_user):
    owner, _, cid = _org_with_customer(make_user)
    user = portal_user(owner, make_user, cid)
    admin = portal_user(owner, make_user, cid, role="customer_admin")
    assert user.patch(f"{user.portal}/account", {"phone": "+91 90000 00000"}).status_code == 403
    ok = user.patch(f"{user.portal}/account", {"notify_status_updates": False})
    assert ok.status_code == 200 and ok.json()["notify_status_updates"] is False
    updated = admin.patch(f"{admin.portal}/account", {"phone": "+91 90000 00000"})
    assert updated.status_code == 200 and updated.json()["customer"]["phone"] == "+91 90000 00000"
    account_id = next(a["id"] for a in owner.get(f"{owner.org}/customers/{cid}").json()["portal_accounts"]
                      if a["email"] == user.email)
    assert owner.delete(f"{owner.org}/customers/{cid}/accounts/{account_id}").status_code == 200
    assert user.get(f"{user.portal}/dashboard").status_code == 404
    # Suspending the customer suspends portal access for everyone on it.
    version = owner.get(f"{owner.org}/customers/{cid}").json()["version"]
    owner.patch(f"{owner.org}/customers/{cid}", {"status": "suspended", "version": version})
    assert admin.get(f"{admin.portal}/dashboard").status_code == 403


def test_status_notifications_are_queued_and_worker_is_honest_without_smtp(make_user, app):
    from app.db.customers import BackgroundJob
    from app.services.email import UnconfiguredMailer
    from app.services.jobs import run_once
    owner, _, cid = _org_with_customer(make_user)
    portal_user(owner, make_user, cid)
    s = owner.create_shipment(customer_id=cid)
    owner.post(f"{owner.org}/shipments/{s['id']}/transitions", {"status": "picked_up"})
    sessions = app.state.services.sessions
    with tenant_sessionmaker(sessions, uuid.UUID(owner.org_id))() as db:   # RLS: direct reads need tenant scope
        jobs = db.scalars(select(BackgroundJob).where(BackgroundJob.organization_id == uuid.UUID(owner.org_id))).all()
        assert len(jobs) == 1 and jobs[0].payload["status"] == "picked_up" and jobs[0].status == "queued"
    counts = run_once(sessions, UnconfiguredMailer())
    assert counts["skipped"] >= 1
    with tenant_sessionmaker(sessions, uuid.UUID(owner.org_id))() as db:   # RLS: direct reads need tenant scope
        jobs = db.scalars(select(BackgroundJob).where(BackgroundJob.organization_id == uuid.UUID(owner.org_id))).all()
        assert {j.result["reason"] for j in jobs} == {"email_not_configured"}
    # With a (capturing) mailer the opted-in portal user gets the e-mail.
    owner.post(f"{owner.org}/shipments/{s['id']}/transitions", {"status": "in_transit"})
    mailer = app.state.services.mailer
    before = len(mailer.outbox)
    assert run_once(sessions, mailer)["succeeded"] >= 1
    assert any(s["tracking_number"] in m.subject for m in mailer.outbox[before:])


def test_background_jobs_cannot_cross_tenants(make_user, app):
    import uuid as _uuid
    from app.api.framework import utcnow
    from app.db.customers import BackgroundJob
    from app.services.email import CapturingMailer
    from app.services.jobs import run_once
    a, b = make_user("Job Tenant A"), make_user("Job Tenant B")
    shipment_b = b.create_shipment()
    sessions = app.state.services.sessions
    with tenant_sessionmaker(sessions, _uuid.UUID(a.org_id)).begin() as db:  # a job owned by A that points at B's shipment
        db.add(BackgroundJob(organization_id=_uuid.UUID(a.org_id), job_type="shipment_status_notification",
                             dedupe_key=f"x-{_uuid.uuid4()}", payload={"shipment_id": shipment_b["id"], "status": "x"},
                             status="queued", attempts=4, max_attempts=5, run_after=utcnow(), created_at=utcnow()))
    run_once(sessions, CapturingMailer())
    with tenant_sessionmaker(sessions, _uuid.UUID(a.org_id))() as db:
        job = db.scalars(select(BackgroundJob).where(BackgroundJob.organization_id == _uuid.UUID(a.org_id))).one()
        assert job.status == "failed" and "shipment_not_found" in job.last_error
