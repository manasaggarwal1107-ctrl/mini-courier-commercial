"""Unit tests for the heuristic multi-vehicle routing engine (app.routing.engine)."""
import random

import pytest

from app.routing.engine import (Job, Problem, Stop, Vehicle, clarke_wright, compatibility, evaluate, improve,
                                nearest_neighbour, optimize, regret_insertion, route_distance)
from app.routing.geo import HaversineEstimator, Point, haversine_m

DEPOT = Point(28.6139, 77.2090)


def east(km: float, north: float = 0.0) -> Point:
    """A point roughly ``km`` east / ``north`` km of the depot (1 deg lat ~ 111 km)."""
    return Point(DEPOT.lat + north / 111.0, DEPOT.lon + km / 97.6)


def job(i, point, *, weight=1000, volume=1000, parcels=1, pickup=None, latest=None, earliest=None,
        priority="normal", heaviest=None, longest=None):
    jid = f"j{i}"
    return Job(jid, f"T{i}", Stop(jid, "delivery", point, 300, earliest, latest),
               Stop(jid, "pickup", pickup, 300) if pickup else None, priority, weight, volume, parcels,
               heaviest or weight, longest)


def van(vid="v1", *, kg=None, cm3=None, parcels=None, max_s=None, speed_kmh=36.0, max_parcel_g=None):
    return Vehicle(vid, vid, 0, speed_kmh / 3.6, kg * 1000 if kg else None, cm3, parcels, max_s, max_parcel_g)


def problem(jobs, vehicles):
    return Problem(DEPOT, jobs, vehicles, HaversineEstimator())


def all_job_ids(sol):
    return {s.job_id for r in sol.routes.values() for s in r}


def test_haversine_known_distance():
    # Delhi -> Mumbai great-circle distance is about 1,150 km.
    assert 1_130_000 < haversine_m(Point(28.6139, 77.2090), Point(19.0760, 72.8777)) < 1_170_000


def test_multiple_vehicles_used_when_one_lacks_capacity():
    jobs = [job(i, east(2 + i), weight=40_000) for i in range(4)]
    p = problem(jobs, [van("a", kg=100), van("b", kg=100)])
    result = optimize(p)
    used = [r for r in result.solution.routes.values() if r]
    assert len(used) == 2 and not result.unassigned
    for vid, stops in result.solution.routes.items():
        assert sum(p.job_by_id[s.job_id].weight_g for s in stops) <= 100_000


@pytest.mark.parametrize("dimension", ["weight", "volume", "parcels"])
def test_capacity_dimensions_are_hard_limits(dimension):
    kwargs = {"weight": dict(kg=5), "volume": dict(cm3=5000), "parcels": dict(parcels=2)}[dimension]
    jobs = [job(i, east(1 + i), weight=2000, volume=2000, parcels=1) for i in range(3)]
    p = problem(jobs, [van("a", **kwargs)])
    result = optimize(p)
    assert result.metrics["assigned_shipments"] == 2
    assert list(result.unassigned.values()) == ["no_feasible_insertion"]


def test_job_too_large_for_every_vehicle_is_reported_with_reason():
    p = problem([job(1, east(3), weight=600_000), job(2, east(4))], [van("a", kg=500)])
    result = optimize(p)
    assert result.unassigned == {"j1": "capacity"}
    assert all_job_ids(result.solution) == {"j2"}


def test_volume_capacity_requires_known_dimensions():
    p = problem([job(1, east(3), volume=None)], [van("a", cm3=1_000_000)])
    assert optimize(p).unassigned == {"j1": "missing_dimensions"}
    # A weight-only vehicle can still carry it.
    assert optimize(problem([job(1, east(3), volume=None)], [van("a", kg=100)])).unassigned == {}


def test_vehicle_parcel_weight_restriction():
    p = problem([job(1, east(3), weight=30_000, heaviest=30_000)], [van("bike", kg=100, max_parcel_g=20_000)])
    assert optimize(p).unassigned == {"j1": "vehicle_parcel_weight_limit"}


def test_time_windows_are_respected_and_waiting_is_allowed():
    # ~10 km away at 36 km/h is ~1000 s of travel; the window opens later, so the van waits.
    j = job(1, east(10), earliest=3600, latest=4000)
    p = problem([j], [van("a", kg=100)])
    ev = evaluate(p, p.vehicles[0], [j.delivery], detail=True)
    assert ev.feasible and ev.schedule[0].service_start_s == 3600 and ev.schedule[0].wait_s > 0


def test_unmeetable_time_window_is_unroutable():
    p = problem([job(1, east(30), latest=600)], [van("a", kg=100)])  # 30 km cannot be reached in 10 min
    assert optimize(p).unassigned == {"j1": "time_window"}


def test_time_window_ordering_beats_distance():
    near_late = job(1, east(2), earliest=7200, latest=9000)
    far_early = job(2, east(8), latest=1800)
    p = problem([near_late, far_early], [van("a", kg=100)])
    result = optimize(p)
    order = [s.job_id for s in result.solution.routes["a"]]
    assert order == ["j2", "j1"]


def test_pickup_precedes_delivery_on_same_vehicle():
    j = job(1, east(6), pickup=east(3, 2))
    p = problem([j, job(2, east(1))], [van("a", kg=100), van("b", kg=100)])
    result = optimize(p)
    for stops in result.solution.routes.values():
        kinds = [(s.job_id, s.kind) for s in stops if s.job_id == "j1"]
        if kinds:
            assert kinds == [("j1", "pickup"), ("j1", "delivery")]
    assert evaluate(p, p.vehicles[0], [j.delivery, j.pickup]).reason == "pickup_after_delivery"


def test_pickup_load_counts_towards_capacity_en_route():
    depot_loaded = job(1, east(8), weight=60_000)
    picked = job(2, east(9), weight=60_000, pickup=east(1))
    p = problem([depot_loaded, picked], [van("a", kg=100)])
    # Picking up before delivering the depot-loaded shipment would exceed 100 kg.
    assert not evaluate(p, p.vehicles[0], [picked.pickup, depot_loaded.delivery, picked.delivery]).feasible
    assert evaluate(p, p.vehicles[0], [depot_loaded.delivery, picked.pickup, picked.delivery]).feasible


def test_max_route_duration():
    p = problem([job(1, east(40))], [van("a", kg=100, max_s=1800)])
    assert optimize(p).unassigned == {"j1": "max_duration"}


def _random_instance(seed, n=30, vehicles=3):
    rng = random.Random(seed)
    jobs = []
    for i in range(n):
        pt = Point(DEPOT.lat + rng.uniform(-0.1, 0.1), DEPOT.lon + rng.uniform(-0.1, 0.1))
        pickup = Point(DEPOT.lat + rng.uniform(-0.1, 0.1), DEPOT.lon + rng.uniform(-0.1, 0.1)) if i % 5 == 0 else None
        jobs.append(job(i, pt, weight=rng.randint(500, 15_000), pickup=pickup,
                        priority=rng.choice(["low", "normal", "high", "urgent"])))
    return problem(jobs, [van(f"v{k}", kg=120, max_s=8 * 3600) for k in range(vehicles)])


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_optimised_plan_is_not_worse_than_nearest_neighbour_baseline(seed):
    result = optimize(_random_instance(seed))
    assert result.baseline is not None and result.comparison is not None
    assert result.metrics["assigned_shipments"] >= result.baseline["assigned_shipments"]
    if result.metrics["assigned_shipments"] == result.baseline["assigned_shipments"]:
        assert result.metrics["total_distance_m"] <= result.baseline["total_distance_m"]


def test_each_construction_produces_feasible_routes_and_improvement_never_worsens():
    p = _random_instance(9, n=25)
    compat, _ = compatibility(p)
    vehicles = {v.id: v for v in p.vehicles}
    for build in (nearest_neighbour, clarke_wright, regret_insertion):
        sol = build(p, compat)
        before = sum(route_distance(p, vehicles[k], r) for k, r in sol.routes.items())
        for k, r in sol.routes.items():
            assert evaluate(p, vehicles[k], r).feasible
        better = improve(p, sol, compat)
        after = sum(route_distance(p, vehicles[k], r) for k, r in better.routes.items())
        assert after <= before
        assert len(all_job_ids(better)) >= len(all_job_ids(sol))


def test_two_opt_removes_a_crossing():
    a, b, c, d = east(5, 5), east(10, 5), east(10, -5), east(5, -5)
    jobs = [job(1, a), job(2, b), job(3, c), job(4, d)]
    p = problem(jobs, [van("v", kg=100)])
    crossed = [jobs[0].delivery, jobs[2].delivery, jobs[1].delivery, jobs[3].delivery]
    from app.routing.engine import Solution
    compat, _ = compatibility(p)
    improved = improve(p, Solution("manual", {"v": crossed}, {}), compat)
    assert route_distance(p, p.vehicles[0], improved.routes["v"]) < route_distance(p, p.vehicles[0], crossed)
    assert improved.stats["two_opt_moves"] + improved.stats["or_opt_moves"] >= 1


def test_results_are_deterministic():
    one, two = optimize(_random_instance(4)), optimize(_random_instance(4))
    strip = lambda r: {k: [(s.job_id, s.kind) for s in v] for k, v in r.solution.routes.items()}  # noqa: E731
    assert strip(one) == strip(two) and one.metrics["total_distance_m"] == two.metrics["total_distance_m"]


def test_metrics_are_consistent_with_routes():
    p = _random_instance(5)
    result = optimize(p)
    m = result.metrics
    assert m["total_distance_m"] == sum(r["distance_m"] for r in m["routes"].values())
    assert m["assigned_shipments"] + m["unassigned_shipments"] == m["input_shipments"] == len(p.jobs)
    assert m["route_count"] == sum(1 for r in result.solution.routes.values() if r)


def test_no_vehicles_reports_every_job():
    result = optimize(problem([job(1, east(1))], []))
    assert result.unassigned == {"j1": "no_vehicles"} and result.metrics["feasibility"] == "infeasible"


def test_nearest_neighbour_method_returns_baseline_only():
    result = optimize(_random_instance(6, n=10), "nearest_neighbour")
    assert result.solution.method == "nearest_neighbour" and result.baseline is None
