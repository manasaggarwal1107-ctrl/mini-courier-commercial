"""Phase 06 API: dispatch-based multi-vehicle route planning, versioning, acceptance and isolation."""
import threading

import pytest
from sqlalchemy import create_engine, text

from api_support import ApiUser, create_depot, located_shipment, setup_dispatch


def _fleet(owner, n_dispatches=2, capacity="500"):
    depot = create_depot(owner)
    dispatches = [setup_dispatch(owner, capacity=capacity) for _ in range(n_dispatches)]
    return depot, dispatches


def _shipments(owner, coords):
    return [owner.post(f"{owner.org}/shipments", located_shipment(lat, lon)).json() for lat, lon in coords]


COORDS = [(28.70, 77.10), (28.71, 77.12), (28.52, 77.30), (28.50, 77.28), (28.65, 77.35), (28.60, 77.05)]


def _plan(owner, depot, dispatches, shipments=(), **extra):
    body = {"dispatch_ids": [d["id"] for d in dispatches], "shipment_ids": [s["id"] for s in shipments],
            "depot_id": depot["id"], **extra}
    return owner.post(f"{owner.org}/route-plans", body)


def test_multi_vehicle_plan_from_assignments_and_unassigned_shipments(make_user):
    owner = make_user("Routing Org")
    depot, dispatches = _fleet(owner)
    shipments = _shipments(owner, COORDS)
    # Two shipments are already on the first dispatch; the rest are offered to the optimiser.
    assert owner.post(f"{owner.org}/dispatches/{dispatches[0]['id']}/assignments",
                      {"shipment_ids": [shipments[0]["id"], shipments[1]["id"]]}).status_code == 200
    r = _plan(owner, depot, dispatches, shipments[2:])
    assert r.status_code == 201, r.text
    plan = r.json()
    assert plan["status"] == "proposed" and plan["plan_number"] >= 1
    assert plan["assigned_count"] == 6 and plan["unassigned_count"] == 0 and plan["feasibility"] == "feasible"
    assert len(plan["routes"]) == 2
    stops = [s for route in plan["routes"] for s in route["stops"]]
    # Submitted shipments still need collecting: a pickup precedes each delivery.
    for sid in {s["shipment_id"] for s in stops}:
        kinds = [s["stop_type"] for s in stops if s["shipment_id"] == sid]
        assert kinds == ["pickup", "delivery"]
    for route in plan["routes"]:
        seqs = [s["sequence"] for s in route["stops"]]
        assert seqs == list(range(1, len(seqs) + 1))
        arrivals = [s["planned_arrival_at"] for s in route["stops"]]
        assert arrivals == sorted(arrivals)
    m = plan["metrics"]
    assert m["input_shipments"] == 6 and m["total_distance_m"] == plan["total_distance_m"] > 0
    assert plan["distance_provider"] == "haversine_estimate"
    assert any(w["code"] == "estimated_distances" for w in plan["warnings"])
    assert plan["baseline_metrics"]["assigned_shipments"] == 6
    assert plan["comparison"]["baseline_method"] == "nearest_neighbour"
    assert plan["metrics"]["total_distance_m"] <= plan["baseline_metrics"]["total_distance_m"]


def test_shipments_without_coordinates_are_reported_not_dropped(make_user):
    owner = make_user("Unroutable Org")
    depot, dispatches = _fleet(owner, 1)
    good = _shipments(owner, COORDS[:2])
    no_coords = owner.create_shipment()  # api_support ADDRESS has no coordinates
    r = _plan(owner, depot, dispatches, good + [no_coords])
    assert r.status_code == 201, r.text
    plan = r.json()
    assert plan["assigned_count"] == 2 and plan["unassigned_count"] == 1 and plan["feasibility"] == "partial"
    [u] = plan["unassigned"]
    assert u["tracking_number"] == no_coords["tracking_number"] and u["reason_code"] == "no_coordinates"
    assert "geocoding" in u["reason"]
    assert any(w["code"] == "missing_coordinates" for w in plan["warnings"])


def test_capacity_limit_leaves_explained_unassigned(make_user):
    owner = make_user("Capacity Org")
    depot, dispatches = _fleet(owner, 1, capacity="6")  # 6 kg van; each shipment weighs 2.5 kg
    shipments = _shipments(owner, COORDS[:3])
    for s in shipments:  # already collected: all three are loaded at the depot together
        assert owner.post(f"{owner.org}/shipments/{s['id']}/transitions", {"status": "picked_up"}).status_code == 200
    r = _plan(owner, depot, dispatches, shipments)
    plan = r.json()
    assert all(s["stop_type"] == "delivery" for s in plan["routes"][0]["stops"])
    assert plan["assigned_count"] == 2 and plan["unassigned"][0]["reason_code"] == "no_feasible_insertion"
    assert plan["routes"][0]["metrics"]["utilization_pct"]["weight"] == pytest.approx(83.3)


def test_accept_applies_assignments_and_creates_dispatch_stops(make_user):
    owner = make_user("Accept Org")
    depot, dispatches = _fleet(owner)
    shipments = _shipments(owner, COORDS[:4])
    plan = _plan(owner, depot, dispatches, shipments).json()
    r = owner.post(f"{owner.org}/route-plans/{plan['id']}/accept", {"note": "Looks good"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "accepted" and all(rt["status"] == "accepted" for rt in r.json()["routes"])
    assigned = set()
    for route in plan["routes"]:
        detail = owner.get(f"{owner.org}/dispatches/{route['dispatch']['id']}").json()
        planned = [s["shipment_id"] for s in route["stops"] if s["stop_type"] == "delivery"]
        active = [a for a in detail["assignments"] if a["status"] == "active"]
        assert [a["shipment"]["id"] for a in sorted(active, key=lambda a: a["sequence"])] == planned
        assert detail["route"]["route_plan_id"] == plan["id"]
        assert [s["sequence"] for s in detail["route"]["stops"]] == [s["sequence"] for s in route["stops"]]
        assert all(s["status"] == "pending" for s in detail["route"]["stops"])
        assigned |= set(planned)
    assert assigned == {s["id"] for s in shipments}
    assert owner.post(f"{owner.org}/route-plans/{plan['id']}/accept").status_code == 409
    assert owner.post(f"{owner.org}/route-plans/{plan['id']}/reject").status_code == 409


def test_reoptimise_creates_new_version_and_preserves_history(make_user):
    owner = make_user("Version Org")
    depot, dispatches = _fleet(owner, 1)
    first = _plan(owner, depot, dispatches, _shipments(owner, COORDS[:3])).json()
    assert owner.post(f"{owner.org}/route-plans/{first['id']}/accept").status_code == 200
    second = owner.post(f"{owner.org}/dispatches/{dispatches[0]['id']}/reoptimize", {"method": "insertion"})
    assert second.status_code == 201, second.text
    second = second.json()
    assert second["parent_plan_id"] == first["id"] and second["plan_number"] == first["plan_number"] + 1
    # Proposing does not overwrite the accepted route.
    assert owner.get(f"{owner.org}/dispatches/{dispatches[0]['id']}/route").json()["route"]["route_plan_id"] == first["id"]
    assert owner.post(f"{owner.org}/route-plans/{second['id']}/accept").status_code == 200
    history = owner.get(f"{owner.org}/route-plans?dispatch_id={dispatches[0]['id']}").json()["items"]
    statuses = {p["id"]: p["status"] for p in history}
    assert statuses == {first["id"]: "superseded", second["id"]: "accepted"}
    old = owner.get(f"{owner.org}/route-plans/{first['id']}").json()
    assert old["routes"][0]["status"] == "superseded" and old["routes"][0]["stops"]  # history kept
    route = owner.get(f"{owner.org}/dispatches/{dispatches[0]['id']}/route").json()["route"]
    assert route["route_plan_id"] == second["id"]


def test_stale_plan_cannot_be_accepted(make_user):
    owner = make_user("Stale Org")
    depot, dispatches = _fleet(owner, 1)
    shipments = _shipments(owner, COORDS[:3])
    plan = _plan(owner, depot, dispatches, shipments[:2]).json()
    owner.post(f"{owner.org}/dispatches/{dispatches[0]['id']}/assignments", {"shipment_ids": [shipments[2]["id"]]})
    r = owner.post(f"{owner.org}/route-plans/{plan['id']}/accept")
    assert r.status_code == 409 and r.json()["error"]["code"] == "stale_plan"


def test_manual_change_after_acceptance_invalidates_route(make_user):
    owner = make_user("Invalidate Org")
    depot, dispatches = _fleet(owner, 1)
    shipments = _shipments(owner, COORDS[:3])
    plan = _plan(owner, depot, dispatches, shipments[:2]).json()
    owner.post(f"{owner.org}/route-plans/{plan['id']}/accept")
    owner.post(f"{owner.org}/dispatches/{dispatches[0]['id']}/assignments", {"shipment_ids": [shipments[2]["id"]]})
    assert owner.get(f"{owner.org}/dispatches/{dispatches[0]['id']}/route").json()["route"] is None
    assert owner.get(f"{owner.org}/route-plans/{plan['id']}").json()["status"] == "superseded"


def test_reject_and_compare(make_user):
    owner = make_user("Compare Org")
    depot, dispatches = _fleet(owner)
    shipments = _shipments(owner, COORDS)
    a = _plan(owner, depot, dispatches, shipments, method="nearest_neighbour").json()
    b = _plan(owner, depot, dispatches, shipments, method="auto").json()
    cmp = owner.get(f"{owner.org}/route-plans/compare?a={a['id']}&b={b['id']}")
    assert cmp.status_code == 200
    delta = cmp.json()["delta"]
    assert delta["comparable"] is True
    assert delta["total_distance_m"] == b["total_distance_m"] - a["total_distance_m"] <= 0
    r = owner.post(f"{owner.org}/route-plans/{a['id']}/reject", {"note": "Longer"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert owner.post(f"{owner.org}/route-plans/{a['id']}/accept").status_code == 409


def test_unavailable_courier_dispatch_is_excluded_with_warning(make_user):
    owner = make_user("Courier Avail Org")
    depot, dispatches = _fleet(owner)
    owner.post(f"{owner.org}/couriers/{dispatches[1]['courier_rec']['id']}/availability", {"availability": "off_duty"})
    plan = _plan(owner, depot, dispatches, _shipments(owner, COORDS[:2])).json()
    assert len(plan["routes"]) == 1
    assert any(w["code"] == "courier_unavailable" for w in plan["warnings"])


def test_dispatch_without_vehicle_is_rejected_with_reason(make_user):
    owner = make_user("Novehicle Org")
    depot = create_depot(owner)
    d = owner.post(f"{owner.org}/dispatches", {}).json()
    r = _plan(owner, depot, [d], _shipments(owner, COORDS[:1]))
    assert r.status_code == 409 and r.json()["error"]["code"] == "dispatch_not_routable"


def test_route_planning_permissions(make_user):
    owner = make_user("Perm Routing Org")
    depot, dispatches = _fleet(owner, 1)
    plan = _plan(owner, depot, dispatches, _shipments(owner, COORDS[:1])).json()
    viewer, courier = make_user(None), make_user(None)
    owner.invite_and_join(viewer, "viewer")
    owner.invite_and_join(courier, "courier")
    assert viewer.get(f"{viewer.org}/route-plans/{plan['id']}").status_code == 200
    assert viewer.post(f"{viewer.org}/route-plans/{plan['id']}/accept").status_code == 403
    assert viewer.post(f"{viewer.org}/route-plans", {"dispatch_ids": [dispatches[0]["id"]],
                                                     "depot_id": depot["id"]}).status_code == 403
    assert courier.get(f"{courier.org}/route-plans").status_code == 403
    assert viewer.post(f"{viewer.org}/depots", {"name": "x"}).status_code == 403


def test_route_plans_are_tenant_isolated(make_user):
    a, b = make_user("Route Tenant A"), make_user("Route Tenant B")
    depot_a, dispatches_a = _fleet(a, 1)
    plan = _plan(a, depot_a, dispatches_a, _shipments(a, COORDS[:2])).json()
    depot_b, dispatches_b = _fleet(b, 1)
    assert b.get(f"{b.org}/route-plans/{plan['id']}").status_code == 404
    assert b.post(f"{b.org}/route-plans/{plan['id']}/accept").status_code == 404
    assert plan["id"] not in {p["id"] for p in b.get(f"{b.org}/route-plans").json()["items"]}
    # Foreign depot / dispatch / shipment ids cannot be smuggled into a run.
    assert _plan(b, depot_a, dispatches_b).status_code == 404
    assert _plan(b, depot_b, dispatches_a).status_code == 404
    shipment_a = a.create_shipment()
    assert _plan(b, depot_b, dispatches_b, [shipment_a]).status_code == 404
    assert b.get(f"{b.org}/dispatches/{dispatches_a[0]['id']}/route").status_code == 404


def test_concurrent_acceptance_of_competing_plans(make_user, is_postgres, app):
    if not is_postgres:
        pytest.skip("Concurrency semantics are verified on PostgreSQL (SQLite serialises all writers)")
    owner = make_user("Concurrent Plans Org")
    depot, dispatches = _fleet(owner, 1)
    shipments = _shipments(owner, COORDS[:3])
    plans = [_plan(owner, depot, dispatches, shipments).json() for _ in range(3)]
    barrier = threading.Barrier(len(plans))
    results: list[int] = []

    def worker(plan):
        client = ApiUser(app)
        client.client.cookies = owner.client.cookies
        client.org_id = owner.org_id
        barrier.wait()
        results.append(client.post(f"{owner.org}/route-plans/{plan['id']}/accept").status_code)

    threads = [threading.Thread(target=worker, args=(p,)) for p in plans]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert sorted(results) == [200, 409, 409], results
    accepted = [p for p in owner.get(f"{owner.org}/route-plans").json()["items"] if p["status"] == "accepted"]
    assert len(accepted) == 1


def test_route_plan_stops_are_immutable_in_postgres(make_user, is_postgres, database_url):
    if not is_postgres:
        pytest.skip("Immutability triggers exist on PostgreSQL only")
    owner = make_user("Immutable Plan Org")
    depot, dispatches = _fleet(owner, 1)
    plan = _plan(owner, depot, dispatches, _shipments(owner, COORDS[:1])).json()
    engine = create_engine(database_url)
    try:
        for stmt in ("UPDATE dispatch_route_plan_stops SET wait_s = 99",
                     "DELETE FROM dispatch_route_plans WHERE id = :id",
                     "UPDATE dispatch_route_plans SET total_distance_m = 1 WHERE id = :id"):
            with engine.connect() as conn:
                # RLS: scope to the owning tenant so the statement reaches the row and the trigger.
                conn.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": owner.org_id})
                with pytest.raises(Exception, match="immutable"):
                    conn.execute(text(stmt), {"id": plan["id"]})
    finally:
        engine.dispose()
