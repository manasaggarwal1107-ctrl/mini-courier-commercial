"""Phase 05: couriers, vehicles, availability, dispatch lifecycle, assignments and conflict prevention."""
from __future__ import annotations

import threading

import pytest

from api_support import ApiUser


def _dispatch(user, courier=None, vehicle=None, planned="2026-12-01T09:00:00Z"):
    body = {"planned_departure_at": planned}
    if courier:
        body["courier_id"] = courier["id"]
    if vehicle:
        body["vehicle_id"] = vehicle["id"]
    r = user.post(f"{user.org}/dispatches", body)
    assert r.status_code == 201, r.text
    return r.json()


def _move(user, dispatch, status, expect=200):
    r = user.post(f"{user.org}/dispatches/{dispatch['id']}/transitions", {"status": status})
    assert r.status_code == expect, r.text
    return r.json()


def _ready_shipment(user, **kw):
    s = user.create_shipment(**kw)
    for status in ("picked_up", "at_facility"):
        assert user.post(f"{user.org}/shipments/{s['id']}/transitions", {"status": status}).status_code == 200
    return s


# ------------------------------------------------------------------ couriers
def test_courier_crud_and_availability(make_user):
    owner = make_user("Courier Org")
    c = owner.create_courier(availability="off_duty", employment_type="contractor", email="RIDER@Example.com")
    assert c["availability"] == "off_duty" and c["email"] == "rider@example.com"
    path = f"{owner.org}/couriers/{c['id']}"
    assert owner.post(f"{path}/availability", {"availability": "available"}).json()["availability"] == "available"
    assert owner.post(f"{path}/availability", {"availability": "assigned"}).status_code == 422  # system-managed
    upd = owner.patch(path, {"version": owner.get(path).json()["version"], "employment_status": "terminated"})
    assert upd.status_code == 200 and upd.json()["availability"] == "unavailable"
    assert owner.post(f"{path}/availability", {"availability": "available"}).status_code == 409
    assert owner.patch(path, {"version": 1, "full_name": "Stale"}).status_code == 409
    listing = owner.get(f"{owner.org}/couriers?employment_status=terminated").json()
    assert listing["pagination"]["total"] == 1


def test_courier_login_link_must_be_member_of_same_org(make_user):
    owner, other = make_user("Link Org"), make_user("Other Link Org")
    staff = make_user(None)
    owner.invite_and_join(staff, "courier")
    linked = owner.create_courier(user_id=staff.me["user"]["id"])
    assert linked["user_id"] == staff.me["user"]["id"]
    dup = owner.post(f"{owner.org}/couriers", {"full_name": "Dup", "user_id": staff.me["user"]["id"]})
    assert dup.status_code == 409
    foreign = owner.post(f"{owner.org}/couriers", {"full_name": "X", "user_id": other.me["user"]["id"]})
    assert foreign.status_code == 422 and foreign.json()["error"]["code"] == "user_not_member"


# ------------------------------------------------------------------ vehicles
def test_vehicle_registration_unique_per_org_only(make_user):
    a, b = make_user("Fleet A"), make_user("Fleet B")
    v = a.create_vehicle(registration_number="dl 01  ab 1234")
    assert v["registration_number"] == "DL 01 AB 1234"
    dup = a.post(f"{a.org}/vehicles", {"registration_number": "DL 01 AB 1234", "vehicle_type": "car",
                                       "capacity_value": 100})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "duplicate_registration"
    assert b.create_vehicle(registration_number="DL 01 AB 1234")["id"] != v["id"]
    assert a.post(f"{a.org}/vehicles", {"registration_number": "OK1", "vehicle_type": "van",
                                        "capacity_value": 0}).status_code == 422
    assert a.post(f"{a.org}/vehicles", {"registration_number": "OK2", "vehicle_type": "spaceship",
                                        "capacity_value": 5}).status_code == 422


def test_vehicle_maintenance_controls_availability(make_user):
    owner = make_user("Maint Org")
    v = owner.create_vehicle()
    path = f"{owner.org}/vehicles/{v['id']}"
    maint = owner.patch(path, {"version": v["version"], "status": "maintenance", "maintenance_notes": "Brakes"})
    assert maint.json()["availability"] == "unavailable"
    assert owner.post(f"{path}/availability", {"availability": "available"}).status_code == 409
    back = owner.patch(path, {"version": maint.json()["version"], "status": "active"})
    assert back.json()["availability"] == "available"


# ------------------------------------------------------------------ dispatch
def test_complete_dispatch_lifecycle(make_user):
    owner = make_user("Dispatch Flow Org")
    courier, vehicle = owner.create_courier(), owner.create_vehicle()
    pickup = owner.create_shipment()                 # created: a pickup stop
    delivery = _ready_shipment(owner)                # at facility: a delivery stop
    d = _dispatch(owner, courier, vehicle)
    assert d["status"] == "planned" and d["reference"].startswith("DSP-")
    r = owner.post(f"{owner.org}/dispatches/{d['id']}/assignments", {"shipment_ids": [pickup["id"], delivery["id"]]})
    assert r.status_code == 200 and r.json()["shipment_count"] == 2
    assert r.json()["load"]["weight_kg"] == 5.0
    assigned = _move(owner, d, "assigned")
    assert assigned["courier"]["availability"] == "assigned" and assigned["vehicle"]["availability"] == "assigned"
    _move(owner, d, "ready")
    started = _move(owner, d, "in_progress")
    assert started["actual_departure_at"] and started["courier"]["availability"] == "on_duty"
    statuses = {a["shipment"]["id"]: a["shipment"]["status"] for a in started["assignments"]}
    assert statuses == {pickup["id"]: "created", delivery["id"]: "out_for_delivery"}
    blocked = _move(owner, d, "completed", expect=409)
    assert blocked["error"]["code"] == "shipments_unresolved"
    owner.post(f"{owner.org}/shipments/{delivery['id']}/transitions", {"status": "delivered"})
    done = _move(owner, d, "completed")
    assert done["completed_at"] and {a["status"] for a in done["assignments"]} == {"completed"}
    assert owner.get(f"{owner.org}/couriers/{courier['id']}").json()["availability"] == "available"
    assert owner.get(f"{owner.org}/vehicles/{vehicle['id']}").json()["availability"] == "available"
    events = owner.get(f"{owner.org}/shipments/{delivery['id']}/events?limit=50").json()["items"]
    assert {"dispatch_assigned", "dispatch_completed"} <= {e["event_type"] for e in events}
    assert _move(owner, d, "cancelled", expect=409)["error"]["code"] == "invalid_transition"


def test_invalid_dispatch_transitions(make_user):
    owner = make_user("Dispatch Rules Org")
    draft = owner.post(f"{owner.org}/dispatches", {}).json()
    assert draft["status"] == "draft"
    assert _move(owner, draft, "assigned", expect=409)["error"]["code"] == "invalid_transition"
    assert _move(owner, draft, "planned", expect=409)["error"]["code"] == "planned_time_required"
    planned = _dispatch(owner)
    assert _move(owner, planned, "assigned", expect=409)["error"]["code"] == "resource_required"
    assert _move(owner, planned, "in_progress", expect=409)["error"]["code"] == "invalid_transition"
    full = _dispatch(owner, owner.create_courier(), owner.create_vehicle())
    _move(owner, full, "assigned")
    assert _move(owner, full, "ready", expect=409)["error"]["code"] == "no_shipments"


def test_courier_and_vehicle_cannot_be_double_booked(make_user):
    owner = make_user("Double Booking Org")
    courier, vehicle, vehicle2 = owner.create_courier(), owner.create_vehicle(), owner.create_vehicle()
    first = _dispatch(owner, courier, vehicle)
    _move(owner, first, "assigned")
    second = _dispatch(owner, courier, vehicle2)
    assert _move(owner, second, "assigned", expect=409)["error"]["code"] == "courier_unavailable"
    courier2 = owner.create_courier()
    third = _dispatch(owner, courier2, vehicle)
    assert _move(owner, third, "assigned", expect=409)["error"]["code"] == "vehicle_unavailable"
    # Manual availability changes are refused while reserved.
    r = owner.post(f"{owner.org}/couriers/{courier['id']}/availability", {"availability": "off_duty"})
    assert r.status_code == 409
    # Releasing (cancel) frees the resources for the next dispatch.
    _move(owner, first, "cancelled")
    assert _move(owner, second, "assigned")["status"] == "assigned"


def test_off_duty_courier_cannot_be_reserved(make_user):
    owner = make_user("Off Duty Org")
    courier = owner.create_courier(availability="off_duty")
    d = _dispatch(owner, courier, owner.create_vehicle())
    assert _move(owner, d, "assigned", expect=409)["error"]["code"] == "courier_unavailable"


def test_shipment_assignment_rules(make_user):
    owner = make_user("Assignment Org")
    d1, d2 = _dispatch(owner), _dispatch(owner)
    s = owner.create_shipment()
    path1 = f"{owner.org}/dispatches/{d1['id']}/assignments"
    assert owner.post(path1, {"shipment_ids": [s["id"]]}).status_code == 200
    dup = owner.post(f"{owner.org}/dispatches/{d2['id']}/assignments", {"shipment_ids": [s["id"]]})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "shipment_already_assigned"
    assert owner.post(f"{owner.org}/shipments/{s['id']}/cancel", {"reason": "x"}).json()["error"]["code"] == "shipment_dispatched"
    assert owner.get(f"{owner.org}/shipments/{s['id']}").json()["dispatch"]["reference"] == d1["reference"]
    assert owner.get(f"{owner.org}/shipments?unassigned=true").json()["pagination"]["total"] == 0
    removed = owner.delete(f"{path1}/{s['id']}", {"reason": "Rerouted"})
    assert removed.status_code == 200 and removed.json()["assignments"][0]["status"] == "removed"
    assert owner.post(f"{owner.org}/dispatches/{d2['id']}/assignments", {"shipment_ids": [s["id"]]}).status_code == 200
    # Ineligible shipments: draft, cancelled, delivered.
    draft = owner.create_shipment(parcels=[], submit=False)
    cancelled = owner.create_shipment()
    owner.post(f"{owner.org}/shipments/{cancelled['id']}/cancel", {"reason": "x"})
    delivered = _ready_shipment(owner)
    for st in ("out_for_delivery", "delivered"):
        owner.post(f"{owner.org}/shipments/{delivered['id']}/transitions", {"status": st})
    for bad in (draft, cancelled, delivered):
        r = owner.post(path1, {"shipment_ids": [bad["id"]]})
        assert r.status_code == 409 and r.json()["error"]["code"] == "shipment_not_dispatchable"


def test_vehicle_capacity_is_enforced(make_user):
    owner = make_user("Capacity Org")
    small = owner.create_vehicle(capacity_value="4", capacity_unit="kg")
    d = _dispatch(owner, vehicle=small)
    s1, s2 = owner.create_shipment(), owner.create_shipment()      # 2.5 kg each
    path = f"{owner.org}/dispatches/{d['id']}/assignments"
    assert owner.post(path, {"shipment_ids": [s1["id"]]}).status_code == 200
    over = owner.post(path, {"shipment_ids": [s2["id"]]})
    assert over.status_code == 409 and over.json()["error"]["code"] == "capacity_exceeded"
    by_count = owner.create_vehicle(capacity_value=1, capacity_unit="parcels")
    d2 = _dispatch(owner, vehicle=by_count)
    assert owner.post(f"{owner.org}/dispatches/{d2['id']}/assignments",
                      {"shipment_ids": [s2["id"], owner.create_shipment()["id"]]}).status_code == 409


def test_dispatch_cancellation_releases_assignments(make_user):
    owner = make_user("Cancel Dispatch Org")
    courier, vehicle = owner.create_courier(), owner.create_vehicle()
    d = _dispatch(owner, courier, vehicle)
    s = owner.create_shipment()
    owner.post(f"{owner.org}/dispatches/{d['id']}/assignments", {"shipment_ids": [s["id"]]})
    _move(owner, d, "assigned")
    cancelled = _move(owner, d, "cancelled")
    assert cancelled["assignments"][0]["status"] == "removed"
    assert owner.get(f"{owner.org}/couriers/{courier['id']}").json()["availability"] == "available"
    assert owner.get(f"{owner.org}/shipments/{s['id']}").json()["dispatch"] is None


def test_dispatcher_can_dispatch_but_not_manage_fleet(make_user):
    owner = make_user("Dispatcher Fleet Org")
    dispatcher = make_user(None)
    owner.invite_and_join(dispatcher, "dispatcher")
    courier, vehicle = owner.create_courier(), owner.create_vehicle()
    assert dispatcher.post(f"{dispatcher.org}/couriers", {"full_name": "x"}).status_code == 403
    assert dispatcher.get(f"{dispatcher.org}/couriers").status_code == 200
    d = _dispatch(dispatcher, courier, vehicle)
    assert _move(dispatcher, d, "assigned")["status"] == "assigned"


@pytest.mark.parametrize("mode", ["courier", "shipment"])
def test_concurrent_requests_cannot_double_book(make_user, is_postgres, app, mode):
    """Real threads against PostgreSQL row locks + partial unique indexes."""
    if not is_postgres:
        pytest.skip("Concurrency semantics are verified on PostgreSQL (SQLite serialises all writers)")
    owner = make_user("Concurrency Org")
    courier = owner.create_courier()
    dispatches = [_dispatch(owner, courier if mode == "courier" else None, owner.create_vehicle())
                  for _ in range(4)]
    shipment = owner.create_shipment()
    barrier = threading.Barrier(len(dispatches))
    results: list[int] = []

    def worker(dispatch):
        client = ApiUser(app)
        client.client.cookies = owner.client.cookies
        client.org_id = owner.org_id
        barrier.wait()
        if mode == "courier":
            r = client.post(f"{owner.org}/dispatches/{dispatch['id']}/transitions", {"status": "assigned"})
        else:
            r = client.post(f"{owner.org}/dispatches/{dispatch['id']}/assignments",
                            {"shipment_ids": [shipment["id"]]})
        results.append(r.status_code)

    threads = [threading.Thread(target=worker, args=(d,)) for d in dispatches]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert sorted(results) == [200, 409, 409, 409], results
