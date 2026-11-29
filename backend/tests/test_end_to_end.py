"""Cross-phase workflows A-D (Wave 2 Part 8) executed end-to-end through the HTTP API."""
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from api_support import EXPRESS_TOTAL, ApiUser, create_depot, located, portal_user, setup_billing, shipment_payload


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@pytest.fixture
def world(make_user):
    """One courier company with billing, a depot, a courier login and a portal customer."""
    owner = make_user("E2E Courier Co")
    billing = setup_billing(owner)
    cid = billing["customer"]["id"]
    customer_user = portal_user(owner, make_user, cid, role="customer_admin")
    courier_user = make_user(None)
    owner.invite_and_join(courier_user, "courier")
    courier = owner.create_courier(user_id=courier_user.me["user"]["id"], availability="available")
    vehicle = owner.create_vehicle()
    depot = create_depot(owner)
    return {"owner": owner, "billing": billing, "cid": cid, "customer": customer_user, "courier_user": courier_user,
            "courier": courier, "vehicle": vehicle, "depot": depot}


def test_workflows_a_b_c_shipment_to_delivery_to_invoice_to_analytics(world):
    owner, customer, courier_user, cid = world["owner"], world["customer"], world["courier_user"], world["cid"]
    # --- A1-3: the customer requests a shipment with parcels; staff approve it; it is priced.
    body = shipment_payload(sender=located(28.6139, 77.2090, contact_name="Warehouse"),
                            recipient=located(28.70, 77.10, contact_name="End Customer", city="Delhi"))
    body.pop("submit")
    req = customer.post(f"{customer.portal}/shipments", body, headers={"Idempotency-Key": f"e2e-{uuid.uuid4().hex}"})
    assert req.status_code == 201 and req.json()["status"] == "requested"
    sid = req.json()["id"]
    assert owner.post(f"{owner.org}/shipments/{sid}/transitions", {"status": "created"}).status_code == 200
    [charge] = owner.get(f"{owner.org}/shipments/{sid}/charges").json()["items"]          # B2: pricing snapshot
    assert charge["total_minor"] == EXPRESS_TOTAL and charge["status"] == "active"
    # --- A4-6: dispatch planning from real assignments; dispatcher accepts the route.
    dispatch = owner.post(f"{owner.org}/dispatches", {
        "courier_id": world["courier"]["id"], "vehicle_id": world["vehicle"]["id"],
        "planned_departure_at": iso(datetime.now(timezone.utc) + timedelta(minutes=2))}).json()
    plan = owner.post(f"{owner.org}/route-plans", {"dispatch_ids": [dispatch["id"]], "shipment_ids": [sid],
                                                    "depot_id": world["depot"]["id"]}).json()
    assert plan["assigned_count"] == 1 and [s["stop_type"] for s in plan["routes"][0]["stops"]] == ["pickup", "delivery"]
    assert owner.post(f"{owner.org}/route-plans/{plan['id']}/accept").status_code == 200
    assert owner.post(f"{owner.org}/dispatches/{dispatch['id']}/transitions", {"status": "assigned"}).status_code == 200
    # --- A7-9, A11: the courier receives the run and records pickup and delivery with proof.
    base = f"{courier_user.org}/courier/dispatches/{dispatch['id']}"
    act = lambda **b: courier_user.post(f"{base}/actions", b, headers={"Idempotency-Key": f"c-{uuid.uuid4().hex}"})  # noqa: E731
    assert [d["id"] for d in courier_user.get(f"{courier_user.org}/courier/dispatches").json()["items"]] == [dispatch["id"]]
    assert act(action="start_run").status_code == 200
    pickup, delivery = courier_user.get(base).json()["stops"]
    assert act(action="arrive", stop_id=pickup["id"]).status_code == 200
    assert act(action="pickup", stop_id=pickup["id"]).status_code == 200
    assert act(action="arrive", stop_id=delivery["id"]).status_code == 200
    done = act(action="deliver", stop_id=delivery["id"], latitude="28.700100", longitude="77.100100",
               proof={"recipient_name": "End Customer", "confirmed": True})
    assert done.status_code == 200 and done.json()["shipment_status"] == "delivered"
    assert act(action="return_to_depot").json()["dispatch"]["status"] == "completed"
    # --- A9: every status went through valid transitions, with dispatch context.
    events = owner.get(f"{owner.org}/shipments/{sid}/events").json()["items"]
    path = [e["status_to"] for e in reversed(events) if e["status_to"]]
    assert path == ["requested", "created", "picked_up", "out_for_delivery", "delivered"]
    # --- A10: the customer sees privacy-safe tracking and the delivery confirmation.
    seen = customer.get(f"{customer.portal}/shipments/{sid}").json()
    assert seen["status"] == "delivered" and seen["delivery_confirmation"]["received_by"] == "End Customer"
    assert "courier" not in str(seen).lower() and world["courier"]["full_name"] not in str(seen)
    public = ApiUser(owner.client.app).get(f"/api/v1/public/tracking/{seen['tracking_number']}").json()
    assert public["status"] == "delivered" and "End Customer" not in str(public)
    # --- B3-8: invoice from the actual charge; customer views it; payment allocated; balance updates.
    inv = owner.post(f"{owner.org}/invoices", {"customer_id": cid}).json()
    assert [ln["tracking_number"] for ln in inv["lines"]] == [seen["tracking_number"]]
    inv = owner.post(f"{owner.org}/invoices/{inv['id']}/issue").json()
    assert customer.get(f"{customer.portal}/invoices/{inv['id']}").json()["balance_minor"] == EXPRESS_TOTAL
    pay = owner.post(f"{owner.org}/payments", {"customer_id": cid, "method": "bank_transfer", "reference": "NEFT-1",
                                               "currency": "INR", "received_on": date.today().isoformat(),
                                               "amount_minor": EXPRESS_TOTAL,
                                               "allocations": [{"invoice_id": inv["id"], "amount_minor": EXPRESS_TOTAL}]},
                     headers={"Idempotency-Key": f"e2e-pay-{uuid.uuid4().hex}"})
    assert pay.status_code == 201
    assert customer.get(f"{customer.portal}/invoices/{inv['id']}").json()["status"] == "paid"
    assert customer.get(f"{customer.portal}/dashboard").json()["billing"]["outstanding_minor"] == 0
    # --- B9 / C: analytics reflect operations and money.
    ops = owner.get(f"{owner.org}/analytics/operations?period=today").json()["kpis"]
    assert ops["delivered_shipments"]["current"] == 1 and ops["delivery_success_rate"]["current"] == 1.0
    assert ops["dispatch_completion_rate"]["current"] == 1.0 and ops["avg_route_distance_km"]["current"] > 0
    assert ops["avg_stop_service_minutes"]["current"] is not None
    [fin] = owner.get(f"{owner.org}/analytics/finance?period=today").json()["summary"]
    assert fin["billed_minor"]["current"] == EXPRESS_TOTAL and fin["collected_minor"]["current"] == EXPRESS_TOTAL
    assert fin["outstanding_minor"] == 0 and fin["recognized_revenue_minor"]["current"] == charge["subtotal_minor"]
    board = owner.get(f"{owner.org}/operations/live").json()
    assert board["counters"]["deliveries_completed_today"] == 1 and board["counters"]["active_dispatches"] == 0


def test_workflow_d_two_organizations_cannot_reach_each_other(world, make_user):
    owner, cid = world["owner"], world["cid"]
    s = owner.create_shipment(customer_id=cid,
                              sender=located(28.6139, 77.2090), recipient=located(28.70, 77.10, city="Delhi"))
    dispatch = owner.post(f"{owner.org}/dispatches", {"courier_id": world["courier"]["id"],
                                                      "vehicle_id": world["vehicle"]["id"],
                                                      "planned_departure_at": "2030-01-01T08:00:00Z"}).json()
    plan = owner.post(f"{owner.org}/route-plans", {"dispatch_ids": [dispatch["id"]], "shipment_ids": [s["id"]],
                                                    "depot_id": world["depot"]["id"]}).json()
    inv = owner.post(f"{owner.org}/invoices", {"customer_id": cid}).json()
    inv = owner.post(f"{owner.org}/invoices/{inv['id']}/issue").json()
    pay = owner.post(f"{owner.org}/payments", {"customer_id": cid, "method": "cash", "currency": "INR",
                                               "received_on": date.today().isoformat(), "amount_minor": 100},
                     headers={"Idempotency-Key": f"d-{uuid.uuid4().hex}"}).json()
    rival = make_user("Rival Courier Co")
    setup_billing(rival)
    org = rival.org
    probes = {
        "route plan": rival.get(f"{org}/route-plans/{plan['id']}"),
        "route compare": rival.get(f"{org}/route-plans/compare?a={plan['id']}&b={plan['id']}"),
        "dispatch": rival.get(f"{org}/dispatches/{dispatch['id']}"),
        "dispatch route": rival.get(f"{org}/dispatches/{dispatch['id']}/route"),
        "dispatch timeline": rival.get(f"{org}/dispatches/{dispatch['id']}/timeline"),
        "tracking events": rival.get(f"{org}/shipments/{s['id']}/events"),
        "customer": rival.get(f"{org}/customers/{cid}"),
        "customer invite": rival.post(f"{org}/customers/{cid}/invitations", {"email": "x@example.com"}),
        "invoice": rival.get(f"{org}/invoices/{inv['id']}"),
        "payment": rival.get(f"{org}/payments/{pay['id']}"),
        "payment allocate": rival.post(f"{org}/payments/{pay['id']}/allocations",
                                       {"allocations": [{"invoice_id": inv["id"], "amount_minor": 1}]}),
        "victim analytics": rival.get(f"{owner.org}/analytics/operations"),
        "victim export": rival.get(f"{owner.org}/exports/invoices"),
        "victim portal": rival.get(f"/api/v1/portal/{owner.org_id}/dashboard"),
    }
    assert {name: r.status_code for name, r in probes.items()} == {name: 404 for name in probes}
    own = {
        "analytics": rival.get(f"{org}/analytics/finance?period=today").json(),
        "invoices": rival.get(f"{org}/exports/invoices?period=today").text,
        "shipments": rival.get(f"{org}/exports/shipments?period=today").text,
        "live": rival.get(f"{org}/operations/live").json(),
        "plans": rival.get(f"{org}/route-plans").json(),
        "customers": rival.get(f"{org}/customers").json(),
    }
    blob = str(own)
    for secret in (inv["number"], s["tracking_number"], plan["id"], dispatch["id"], cid, pay["id"]):
        assert secret not in blob, secret
    assert own["analytics"]["summary"] == []
