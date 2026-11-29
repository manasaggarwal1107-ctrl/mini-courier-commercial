"""Cross-tenant security acceptance tests.

Organization A and Organization B each have an owner. B must not be able to read,
modify, delete, reference or assign anything belonging to A by changing ids in
URLs, bodies or headers - and the database itself must refuse cross-tenant links.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from app.db.operations import Dispatch, DispatchAssignment, ShipmentParcel


@pytest.fixture
def tenants(make_user):
    a, b = make_user("Tenant A"), make_user("Tenant B")
    data = {"shipment": a.create_shipment(), "courier": a.create_courier(), "vehicle": a.create_vehicle()}
    r = a.post(f"{a.org}/dispatches", {"planned_departure_at": "2026-12-01T09:00:00Z"})
    data["dispatch"] = r.json()
    return a, b, data


def test_b_cannot_read_a_resources_via_own_org_path(tenants):
    a, b, d = tenants
    s = d["shipment"]
    for path in (f"/shipments/{s['id']}", f"/shipments/{s['id']}/events", f"/shipments/{s['id']}/parcels",
                 f"/shipments/by-tracking/{s['tracking_number']}", f"/couriers/{d['courier']['id']}",
                 f"/vehicles/{d['vehicle']['id']}", f"/dispatches/{d['dispatch']['id']}"):
        r = b.get(b.org + path)
        assert r.status_code == 404, path
    for path in ("/shipments", "/couriers", "/vehicles", "/dispatches"):
        assert b.get(b.org + path).json()["pagination"]["total"] == 0, path
    assert b.get(f"{b.org}/shipments?q={s['tracking_number']}").json()["items"] == []


def test_b_cannot_use_a_org_path_or_header(tenants):
    a, b, d = tenants
    assert b.get(a.org).status_code == 404
    assert b.get(f"{a.org}/shipments").status_code == 404
    assert b.get(f"{a.org}/shipments/{d['shipment']['id']}").status_code == 404
    assert b.post(f"{a.org}/shipments", {}).status_code == 404
    assert b.get(f"{a.org}/members").status_code == 404
    assert b.get("/api/state", headers={"X-Organization-Id": a.org_id}).status_code == 404


def test_b_cannot_modify_or_delete_a_resources(tenants):
    a, b, d = tenants
    s = d["shipment"]
    parcel_id = s["parcels"][0]["id"]
    attempts = [
        b.patch(f"{b.org}/shipments/{s['id']}", {"version": s["version"], "priority": "low"}),
        b.post(f"{b.org}/shipments/{s['id']}/transitions", {"status": "picked_up"}),
        b.post(f"{b.org}/shipments/{s['id']}/cancel", {"reason": "sabotage"}),
        b.post(f"{b.org}/shipments/{s['id']}/events", {"event_type": "note", "description": "x"}),
        b.post(f"{b.org}/shipments/{s['id']}/parcels", {"weight_kg": 1}),
        b.patch(f"{b.org}/shipments/{s['id']}/parcels/{parcel_id}", {"weight_kg": 9}),
        b.delete(f"{b.org}/shipments/{s['id']}/parcels/{parcel_id}"),
        b.patch(f"{b.org}/couriers/{d['courier']['id']}", {"version": 1, "full_name": "x"}),
        b.post(f"{b.org}/couriers/{d['courier']['id']}/availability", {"availability": "off_duty"}),
        b.patch(f"{b.org}/vehicles/{d['vehicle']['id']}", {"version": 1, "make": "x"}),
        b.patch(f"{b.org}/dispatches/{d['dispatch']['id']}", {"version": 1, "notes": "x"}),
        b.post(f"{b.org}/dispatches/{d['dispatch']['id']}/transitions", {"status": "cancelled"}),
    ]
    assert [r.status_code for r in attempts] == [404] * len(attempts)
    # A's data is untouched.
    fresh = a.get(f"{a.org}/shipments/{s['id']}").json()
    assert fresh["status"] == "created" and fresh["priority"] == "high" and len(fresh["parcels"]) == 1
    assert a.get(f"{a.org}/couriers/{d['courier']['id']}").json()["full_name"] == d["courier"]["full_name"]


def test_b_cannot_assign_a_courier_vehicle_or_shipment(tenants):
    a, b, d = tenants
    # Referencing A's courier/vehicle when creating or editing B's dispatch.
    r = b.post(f"{b.org}/dispatches", {"courier_id": d["courier"]["id"]})
    assert r.status_code == 404 and r.json()["error"]["code"] == "courier_not_found"
    r = b.post(f"{b.org}/dispatches", {"vehicle_id": d["vehicle"]["id"]})
    assert r.status_code == 404
    own = b.post(f"{b.org}/dispatches", {"planned_departure_at": "2026-12-01T09:00:00Z"}).json()
    r = b.patch(f"{b.org}/dispatches/{own['id']}", {"version": own["version"], "courier_id": d["courier"]["id"]})
    assert r.status_code == 404
    # Assigning A's shipment to B's dispatch, alone or mixed with B's own shipment.
    mine = b.create_shipment()
    r = b.post(f"{b.org}/dispatches/{own['id']}/assignments", {"shipment_ids": [d["shipment"]["id"]]})
    assert r.status_code == 404
    r = b.post(f"{b.org}/dispatches/{own['id']}/assignments", {"shipment_ids": [mine["id"], d["shipment"]["id"]]})
    assert r.status_code == 404
    assert b.get(f"{b.org}/dispatches/{own['id']}").json()["shipment_count"] == 0
    # Assigning B's shipment into A's dispatch.
    r = b.post(f"{b.org}/dispatches/{d['dispatch']['id']}/assignments", {"shipment_ids": [mine["id"]]})
    assert r.status_code == 404


def test_b_cannot_link_a_member_as_courier(tenants):
    a, b, _ = tenants
    r = b.post(f"{b.org}/couriers", {"full_name": "Poached", "user_id": a.me["user"]["id"]})
    assert r.status_code == 422


def test_planner_workspaces_are_isolated(make_user):
    a, b = make_user("Planner A"), make_user("Planner B")
    assert a.post("/api/reset").status_code == 200
    a_state = a.get("/api/state").json()
    assert len(a_state["parcels"]) == 24 and a_state["graph"]["locations"]
    b_state = b.get("/api/v1/state").json()
    assert b_state["parcels"] == [] and b_state["graph"] == {"locations": [], "roads": []}
    # Same names/codes may exist in both orgs (uniqueness is per organization).
    assert b.post("/api/reset").status_code == 200
    parcel_id = a_state["parcels"][0]["id"]
    assert b.request("DELETE", f"/api/parcels/{parcel_id}").status_code == 200
    assert any(p["id"] == parcel_id for p in a.get("/api/parcels").json()["parcels"])
    assert a.post("/api/optimise").status_code == 200
    assert b.get("/api/result").json()["result"] is None
    assert a.get("/api/result").json()["result"] is not None


def test_database_rejects_cross_tenant_references(tenants, app):
    """Defence in depth: composite (organization_id, id) foreign keys."""
    a, b, d = tenants
    b_org = uuid.UUID(b.org_id)
    attempts = [
        ShipmentParcel(organization_id=b_org, shipment_id=uuid.UUID(d["shipment"]["id"]), sequence=99, weight_g=1),
        Dispatch(organization_id=b_org, reference=f"X-{uuid.uuid4().hex[:6]}", status="draft",
                 courier_id=uuid.UUID(d["courier"]["id"])),
        DispatchAssignment(organization_id=b_org, dispatch_id=uuid.UUID(d["dispatch"]["id"]),
                           shipment_id=uuid.UUID(d["shipment"]["id"]), status="active"),
    ]
    from app.db.tenancy import tenant_sessionmaker
    for row in attempts:
        with pytest.raises(IntegrityError):
            # Bind B's tenant so RLS admits the row; the composite FK must still refuse it.
            with tenant_sessionmaker(app.state.services.sessions, b_org).begin() as session:
                session.add(row)
                session.flush()


def test_tenant_repository_requires_org():
    from app.repositories.tenant import TenantRepository
    from app.repositories.planning import PlanningRepository
    with pytest.raises(RuntimeError):
        TenantRepository(None, None)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError):
        PlanningRepository(None, None)  # type: ignore[arg-type]
