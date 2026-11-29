# Routing Engine (Phase 06)

Status: implemented and tested (Wave 2). Code: `backend/app/routing/` (pure), `backend/app/services/routing.py` (application), `backend/app/services/route_state.py`.

## What it is — and is not

A **heuristic** capacity- and time-window-aware multi-vehicle route planner. It produces feasible plans for the constraints listed below and measurably shorter routes than its nearest-neighbour baseline on the recorded benchmark, but it has **no optimality guarantee** and is **not an exact VRP solver**. Every plan and screen says "heuristic"/"estimated".

The academic algorithms (Merge Sort, 0/1 Knapsack, Dijkstra, Nearest Neighbour TSP, route heuristic in `app/algorithms/`) are unchanged and still power the per-organization planner workspace. The new engine reuses the project's **Merge Sort** to order Clarke-Wright savings and insertion seeds.

## Modelled constraints (all hard)

| Constraint | Source data | How |
|---|---|---|
| Multiple vehicles | dispatches in the run (each with courier + vehicle) | one route per dispatch |
| Depot start/end | `depots` (trusted coordinates required) | single depot per run |
| Capacity: weight / volume / parcels | vehicle `capacity_value`+`capacity_unit`, optional `volume_capacity_m3`, `parcel_capacity`; parcel grams / mm | running load checked at every stop (g, cm³, count) |
| Pickup before delivery | shipments still `created`/`awaiting_pickup` need collection at the sender | paired stops on the same vehicle; picked-up/at-facility shipments load at the depot |
| Time windows | `pickup_window_*`, `delivery_window_*`; `expected_delivery_at` is the delivery deadline when no window end | window on start of service; early arrival waits; late = infeasible |
| Service time | run options (default 5 min pickup / 5 min delivery) | added at each stop |
| Max route duration | run option or `vehicles.max_route_minutes` | depot departure → return |
| Vehicle limitations | `max_parcel_weight_g`, `max_parcel_length_mm`; volume capacity rejects parcels without dimensions | compatibility screening |
| Courier availability | courier `employment_status` and `availability` | unavailable couriers' dispatches excluded with a warning |
| Priority | shipment priority (weights low 1, normal 2, high 4, urgent 8) | objective = minimise unassigned priority weight, then distance |

Units are consistent everywhere: metres, seconds from run start, grams, cm³, parcel count.

## Pipeline (`engine.optimize`)

1. **Compatibility screening**: each job alone on each vehicle. A job that fits no vehicle is unroutable with the most specific reason (`time_window`, `max_duration`, `capacity`, `missing_dimensions`, `vehicle_parcel_length_limit`, `vehicle_parcel_weight_limit`, `no_vehicles`). The service adds `no_coordinates` and `no_parcels` before the engine runs.
2. **Baseline**: greedy nearest-neighbour fill, vehicle by vehicle, always choosing the nearest stop that keeps the route completable.
3. **Construction** (method `auto` runs both): Clarke-Wright parallel savings (merges checked for feasibility on any compatible vehicle, then routes are matched best-fit to real vehicles, leftovers repaired by insertion); regret-2 cheapest insertion with cached per-(job, vehicle) insertions.
4. **Improvement**: intra-route 2-opt, Or-opt (segments of 1–3 stops), inter-route job relocation, and re-insertion of left-over jobs; repeated until no move improves or the time budget (4 s per API run) is used.
5. **Selection**: lowest (unassigned priority weight, total distance). Jobs still unplaced are reported as `no_feasible_insertion` ("every route is full…"), never dropped.

Distances come from a `DistanceProvider`; the only built-in one is `HaversineEstimator` (great-circle × 1.3 circuity, **estimated**). Speeds default per vehicle type (bicycle 12, motorcycle/car 25, van 22, truck 20 km/h) or `vehicles.average_speed_kmh`. Geocoding is not implemented: `NotConfiguredGeocoder` refuses, so no coordinate is ever invented. A paid/external provider requires owner approval and a new provider class.

## Persistence and versioning

* `dispatch_route_plans` — one optimisation run, numbered per organization (`plan_number`), with options, input snapshot, metrics, baseline metrics, comparison, warnings, unroutable list and `dispatch_versions` (optimistic snapshot). Immutable except decision fields (PostgreSQL trigger `courier_guard_immutable`).
* `dispatch_route_plan_routes` / `dispatch_route_plan_stops` — proposed per-vehicle routes and scheduled stops (planned arrival/departure, wait, service, leg distance/time, window, load after stop). Stops are append-only.
* `dispatch_stops` — operational stops created on acceptance; courier actual times recorded here.

Lifecycle: `proposed` → `accepted` | `rejected`; an accepted plan becomes `superseded` when a newer plan for the same dispatch is accepted or when dispatch assignments are changed by hand (stops are marked `superseded`, never deleted). A partial unique index allows **one accepted route per dispatch**. Acceptance locks the plan and dispatches and fails with `stale_plan` if any dispatch changed since the plan was computed (tested with concurrent threads on PostgreSQL: exactly one of three competing plans is accepted).

Re-optimisation (`POST /dispatches/{id}/reoptimize`) creates a new plan with `parent_plan_id`; the accepted route stays active until the new plan is accepted.

## Metrics recorded per run

Input/assigned/unassigned shipment counts, vehicles, route count, total distance, total duration, per-dimension capacity utilisation (peak load / capacity), method requested and used, candidates evaluated, local-search move counts, execution time, feasibility (`feasible`/`partial`/`infeasible`), warnings, and the nearest-neighbour baseline with distance/assignment deltas.

## Benchmark (reproducible)

`python scripts/benchmark_routing.py` → `docs/benchmarks/routing_results.{json,md}`. Synthetic seeded instances (20–150 jobs, 2–10 vans, 20 % pickup-delivery, 20 % deadlines). Executed 2026-11-28 on Windows/Python 3.13.7: the better of the two improved constructions was **8.7 %–30.7 % shorter** than nearest-neighbour on all 12 instances, and assigned **more** shipments on 5 instances (where the baseline left jobs unplaced, distances are not like-for-like). Runtime ≤ 5.4 s at 150 jobs without a budget; the API caps runs at 150 shipments / 15 dispatches and 4 s of improvement. These numbers describe synthetic data only.

## API

`GET/POST /depots`, `PATCH /depots/{id}`, `GET/POST /route-plans`, `GET /route-plans/compare?a=&b=`, `GET /route-plans/{id}`, `POST /route-plans/{id}/accept|reject`, `POST /dispatches/{id}/reoptimize`, `GET /dispatches/{id}/route` (all under `/api/v1/organizations/{org_id}`; view = `dispatch.view`, change = `dispatch.manage`, depots = `vehicles.manage`).

## Known limitations

Single depot per run; one active dispatch per courier/vehicle (no multi-trip calendars); straight-line distance estimates; no traffic or road network; soft constraints (driver breaks, skills) not modelled; time budget makes very large runs best-effort; maps are a schematic plot of recorded coordinates, not a map provider.
