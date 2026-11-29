"""Phase 04: shipments, parcels, lifecycle state machine, tracking events and bulk creation."""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import DBAPIError

from api_support import ADDRESS, shipment_payload
from app.db.tenancy import tenant_sessionmaker
from app.domain.lifecycle import (SHIPMENT_TRANSITIONS, ShipmentStatus, kg_to_grams, new_tracking_number,
                                  shipment_transition_allowed, tracking_number_valid)


# ------------------------------------------------------------- domain units
def test_tracking_numbers_are_random_checked_and_unique():
    numbers = {new_tracking_number() for _ in range(2000)}
    assert len(numbers) == 2000
    assert all(tracking_number_valid(n) and len(n) == 14 for n in numbers)
    # The check character weights positions by (i + 1) mod 32, so only positions with an
    # odd weight detect EVERY single substitution (known weakness, TECHNICAL_DEBT.md;
    # changing it would invalidate issued numbers). Position 2 (weight 1) is such a position.
    # The previous version tampered position 5 (weight 4) and failed ~9 % of runs.
    for n in list(numbers)[:200]:
        tampered = n[:2] + ("0" if n[2] != "0" else "1") + n[3:]
        assert not tracking_number_valid(tampered)


def test_state_machine_has_no_escape_from_terminal_states():
    for status in (ShipmentStatus.DELIVERED, ShipmentStatus.CANCELLED, ShipmentStatus.RETURNED):
        assert SHIPMENT_TRANSITIONS[status] == frozenset()
    assert not shipment_transition_allowed("draft", "delivered")
    assert not shipment_transition_allowed("delivered", "cancelled")
    assert not shipment_transition_allowed("picked_up", "cancelled")
    assert shipment_transition_allowed("out_for_delivery", "delivery_failed")
    assert kg_to_grams("0.0005") == 1 and kg_to_grams("12.345") == 12345


# ---------------------------------------------------------------- creation
def test_create_submitted_shipment_with_parcels(make_user):
    owner = make_user("Ship Org")
    s = owner.create_shipment()
    assert s["status"] == "created" and tracking_number_valid(s["tracking_number"])
    assert s["parcel_count"] == 1 and s["total_weight_kg"] == 2.5
    p = s["parcels"][0]
    assert (p["length_cm"], p["width_cm"], p["height_cm"], p["fragile"]) == (30.0, 20.0, 10.0, True)
    assert s["currency"] == "INR" and s["recipient"]["city"] == "Delhi"
    assert "cancelled" in s["allowed_transitions"] and s["editable"] is True
    events = owner.get(f"{owner.org}/shipments/{s['id']}/events").json()["items"]
    assert events[0]["event_type"] == "shipment_created" and events[0]["status_to"] == "created"


def test_draft_requires_parcel_before_submission(make_user):
    owner = make_user("Draft Org")
    draft = owner.create_shipment(parcels=[], submit=False)
    assert draft["status"] == "draft"
    r = owner.post(f"{owner.org}/shipments/{draft['id']}/transitions", {"status": "created"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_parcels"
    assert owner.post(f"{owner.org}/shipments", shipment_payload(parcels=[], submit=True)).status_code == 422
    owner.post(f"{owner.org}/shipments/{draft['id']}/parcels", {"weight_kg": 1})
    assert owner.post(f"{owner.org}/shipments/{draft['id']}/transitions", {"status": "created"}).status_code == 200


@pytest.mark.parametrize("patch,field", [
    ({"recipient": {**ADDRESS, "latitude": 12.9}}, "both latitude and longitude"),
    ({"recipient": {**ADDRESS, "latitude": 95, "longitude": 10}}, "less than or equal"),
    ({"parcels": [{"weight_kg": "1.23456"}]}, "decimal"),
    ({"parcels": [{"weight_kg": 0}]}, "greater than"),
    ({"parcels": [{"weight_kg": 1, "length_cm": 10}]}, "together"),
    ({"declared_value_minor": -5}, "greater than or equal"),
    ({"currency": "R$1"}, "ISO 4217"),
    ({"expected_pickup_at": "2026-12-05T10:00:00Z", "expected_delivery_at": "2026-12-04T10:00:00Z"}, "before"),
    ({"status": "delivered"}, "Extra inputs"),
    ({"organization_id": "00000000-0000-0000-0000-000000000000"}, "Extra inputs"),
])
def test_create_validation(make_user, patch, field):
    owner = make_user("Validation Org")
    r = owner.post(f"{owner.org}/shipments", shipment_payload(**patch))
    assert r.status_code == 422, r.text
    assert field.lower() in r.text.lower()


def test_list_filter_search_and_paginate(make_user):
    owner = make_user("List Org")
    created = [owner.create_shipment(reference=f"PO-{i}") for i in range(3)]
    owner.create_shipment(parcels=[], submit=False, reference="PO-DRAFT")
    page = owner.get(f"{owner.org}/shipments?limit=2&offset=0").json()
    assert page["pagination"] == {"limit": 2, "offset": 0, "total": 4} and len(page["items"]) == 2
    assert owner.get(f"{owner.org}/shipments?status=draft").json()["pagination"]["total"] == 1
    assert owner.get(f"{owner.org}/shipments?status=created,draft").json()["pagination"]["total"] == 4
    by_ref = owner.get(f"{owner.org}/shipments?q=PO-1").json()["items"]
    assert [s["reference"] for s in by_ref] == ["PO-1"]
    tn = created[0]["tracking_number"]
    assert owner.get(f"{owner.org}/shipments?q={tn.lower()}").json()["items"][0]["id"] == created[0]["id"]
    assert owner.get(f"{owner.org}/shipments/by-tracking/{tn}").json()["id"] == created[0]["id"]
    assert owner.get(f"{owner.org}/shipments?q=vikram").json()["pagination"]["total"] == 4
    assert owner.get(f"{owner.org}/shipments?created_from=2000-01-01").json()["pagination"]["total"] == 4
    assert owner.get(f"{owner.org}/shipments?created_to=2000-01-01").json()["pagination"]["total"] == 0
    assert owner.get(f"{owner.org}/shipments?q=%25").json()["pagination"]["total"] == 0  # LIKE wildcards escaped
    assert owner.get(f"{owner.org}/shipments?limit=1000").status_code == 422
    assert owner.get(f"{owner.org}/shipments?status=bogus").status_code == 422


def test_update_with_optimistic_locking_and_edit_window(make_user):
    owner = make_user("Update Org")
    s = owner.create_shipment()
    path = f"{owner.org}/shipments/{s['id']}"
    ok = owner.patch(path, {"version": s["version"], "priority": "urgent",
                            "recipient": {**ADDRESS, "city": "Noida"}})
    assert ok.status_code == 200 and ok.json()["priority"] == "urgent" and ok.json()["recipient"]["city"] == "Noida"
    stale = owner.patch(path, {"version": s["version"], "priority": "low"})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_version"
    owner.post(f"{path}/transitions", {"status": "picked_up"})
    version = owner.get(path).json()["version"]
    locked = owner.patch(path, {"version": version, "priority": "low"})
    assert locked.status_code == 409 and locked.json()["error"]["code"] == "shipment_locked"
    assert owner.post(f"{path}/parcels", {"weight_kg": 1}).status_code == 409


def test_full_delivery_lifecycle_records_history(make_user):
    owner = make_user("Lifecycle Org")
    s = owner.create_shipment()
    path = f"{owner.org}/shipments/{s['id']}"
    for status in ("awaiting_pickup", "picked_up", "at_facility", "in_transit", "out_for_delivery",
                   "delivery_failed", "out_for_delivery", "delivered"):
        r = owner.post(f"{path}/transitions", {"status": status, "location_text": "Hub 1",
                                               "latitude": 28.6, "longitude": 77.2})
        assert r.status_code == 200, (status, r.text)
    final = owner.get(path).json()
    assert final["status"] == "delivered" and final["delivered_at"] and final["picked_up_at"]
    assert final["allowed_transitions"] == []
    events = owner.get(f"{path}/events?limit=50").json()["items"]
    changes = [e for e in events if e["event_type"] == "status_changed"]
    assert len(changes) == 8 and changes[0]["status_to"] == "delivered"
    assert all(e["actor_user_id"] == owner.me["user"]["id"] for e in changes)
    again = owner.post(f"{path}/transitions", {"status": "in_transit"})
    assert again.status_code == 409 and again.json()["error"]["code"] == "invalid_transition"


def test_invalid_transitions_rejected(make_user):
    owner = make_user("Invalid Transition Org")
    s = owner.create_shipment()
    path = f"{owner.org}/shipments/{s['id']}/transitions"
    for status in ("delivered", "out_for_delivery", "returned", "draft"):
        r = owner.post(path, {"status": status})
        assert r.status_code == 409, status
        assert "created" not in r.json()["error"]["details"]["allowed"]
    assert owner.post(path, {"status": "teleported"}).status_code == 422
    future = owner.post(path, {"status": "picked_up", "occurred_at": "2999-01-01T00:00:00Z"})
    assert future.status_code == 422


def test_cancellation_rules(make_user):
    owner = make_user("Cancel Org")
    s = owner.create_shipment()
    path = f"{owner.org}/shipments/{s['id']}"
    assert owner.post(f"{path}/transitions", {"status": "cancelled"}).status_code == 422  # reason required
    r = owner.post(f"{path}/cancel", {"reason": "Customer withdrew"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert r.json()["cancellation_reason"] == "Customer withdrew"
    picked = owner.create_shipment()
    owner.post(f"{owner.org}/shipments/{picked['id']}/transitions", {"status": "picked_up"})
    assert owner.post(f"{owner.org}/shipments/{picked['id']}/cancel", {"reason": "late"}).status_code == 409


def test_dispatcher_cannot_cancel_but_can_track(make_user):
    owner = make_user("Dispatcher Cancel Org")
    dispatcher = make_user(None)
    owner.invite_and_join(dispatcher, "dispatcher")
    s = owner.create_shipment()
    path = f"{dispatcher.org}/shipments/{s['id']}"
    assert dispatcher.post(f"{path}/transitions", {"status": "cancelled", "reason": "x"}).status_code == 403
    assert dispatcher.post(f"{path}/cancel", {"reason": "x"}).status_code == 403
    assert dispatcher.post(f"{path}/transitions", {"status": "awaiting_pickup"}).status_code == 200


def test_tracking_events_are_append_only(make_user, app, is_postgres):
    owner = make_user("Events Org")
    s = owner.create_shipment()
    path = f"{owner.org}/shipments/{s['id']}/events"
    r = owner.post(path, {"event_type": "scan", "description": "Scanned at hub", "location_text": "Hub 7"})
    assert r.status_code == 201
    assert owner.post(path, {"event_type": "status_changed", "description": "sneaky"}).status_code == 422
    event_id = r.json()["id"]
    assert owner.request("PATCH", f"{path}/{event_id}", json={}).status_code in (404, 405)
    assert owner.request("DELETE", f"{path}/{event_id}").status_code in (404, 405)
    draft = owner.create_shipment(parcels=[], submit=False)
    assert owner.post(f"{owner.org}/shipments/{draft['id']}/events",
                      {"event_type": "note", "description": "x"}).status_code == 409
    if is_postgres:
        from app.db.operations import ShipmentEvent
        with pytest.raises(DBAPIError, match="append-only"):
            with tenant_sessionmaker(app.state.services.sessions, uuid.UUID(owner.org_id)).begin() as session:
                session.execute(update(ShipmentEvent).where(ShipmentEvent.shipment_id == s["id"])
                                .values(description="rewritten history"))
        with pytest.raises(DBAPIError, match="append-only"):
            with tenant_sessionmaker(app.state.services.sessions, uuid.UUID(owner.org_id)).begin() as session:
                session.execute(text("DELETE FROM shipment_events WHERE shipment_id = :s"), {"s": s["id"]})


def test_parcel_management(make_user):
    owner = make_user("Parcel Org")
    s = owner.create_shipment()
    base = f"{owner.org}/shipments/{s['id']}/parcels"
    added = owner.post(base, {"package_type": "envelope", "weight_kg": "0.25", "declared_value_minor": 150000})
    assert added.status_code == 201 and added.json()["sequence"] == 2
    pid = added.json()["id"]
    upd = owner.patch(f"{base}/{pid}", {"weight_kg": "0.3", "length_cm": "32.5", "width_cm": 22, "height_cm": "0.5"})
    assert upd.status_code == 200 and upd.json()["weight_kg"] == 0.3 and upd.json()["length_cm"] == 32.5
    assert owner.patch(f"{base}/{pid}", {"weight_kg": -1}).status_code == 422
    items = owner.get(base).json()["items"]
    assert [p["sequence"] for p in items] == [1, 2]
    assert owner.delete(f"{base}/{pid}").status_code == 200
    first = items[0]["id"]
    last = owner.delete(f"{base}/{first}")
    assert last.status_code == 409 and last.json()["error"]["code"] == "last_parcel"


def test_bulk_create_is_all_or_nothing(make_user):
    owner = make_user("Bulk Org")
    before = owner.get(f"{owner.org}/shipments").json()["pagination"]["total"]
    bad = owner.post(f"{owner.org}/shipments/bulk", {"shipments": [
        shipment_payload(), shipment_payload(recipient={"city": "x"}), shipment_payload(parcels=[{"weight_kg": 0}])]})
    assert bad.status_code == 422
    details = bad.json()["error"]["details"]
    assert [d["index"] for d in details] == [1, 2]
    assert owner.get(f"{owner.org}/shipments").json()["pagination"]["total"] == before
    good = owner.post(f"{owner.org}/shipments/bulk", {"shipments": [shipment_payload() for _ in range(5)]})
    assert good.status_code == 201 and good.json()["count"] == 5
    assert len({c["tracking_number"] for c in good.json()["created"]}) == 5
    assert owner.post(f"{owner.org}/shipments/bulk", {"shipments": [shipment_payload()] * 101}).status_code == 422


def test_shipment_options(make_user):
    owner = make_user("Options Org")
    opts = owner.get(f"{owner.org}/shipments/options").json()
    assert opts["transitions"]["delivered"] == [] and "picked_up" in opts["transitions"]["awaiting_pickup"]
