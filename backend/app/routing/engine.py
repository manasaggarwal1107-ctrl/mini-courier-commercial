"""Capacity- and time-window-aware multi-vehicle route construction and improvement.

This is a HEURISTIC engine. It produces feasible plans for the constraints it
models and measurably shorter routes than its nearest-neighbour baseline on the
recorded benchmarks, but it gives no optimality guarantee and is not an exact
Vehicle Routing Problem solver.

Modelled constraints (all hard):
* multiple vehicles starting and ending at one depot per run;
* capacity in up to three dimensions (grams, cubic centimetres, parcel count),
  checked against the running load at every stop;
* pickup-before-delivery on the same vehicle for shipments not yet collected
  (shipments already in the network are loaded at the depot);
* time windows on the start of service (early arrival waits, late is infeasible);
* stop service durations; maximum route duration;
* vehicle restrictions (heaviest / longest parcel a vehicle can carry; a volume
  capacity cannot accept parcels with unknown dimensions).

Pipeline (``optimize``):
1. Compatibility screening: each job is tested alone on each vehicle. Jobs that
   fit no vehicle are reported as unroutable with the concrete reason.
2. Baseline: greedy nearest-neighbour fill (vehicle by vehicle).
3. Construction: Clarke-Wright parallel savings (ordered with the project's
   own Merge Sort) and regret-2 cheapest insertion.
4. Improvement of each construction: intra-route 2-opt and Or-opt (segments of
   1-3 stops) plus inter-route job relocation, then re-insertion of left-over jobs.
5. The best solution by (priority-weighted unassigned, total distance) wins.

Units: metres, seconds (offset from the run start), grams, cm^3, parcels.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence

from ..algorithms.sorting import merge_sort
from .geo import DistanceProvider, Point

PRIORITY_WEIGHT = {"low": 1, "normal": 2, "high": 4, "urgent": 8}
METHODS = ("auto", "savings", "insertion", "nearest_neighbour")


# ------------------------------------------------------------------ model
@dataclass
class Stop:
    job_id: str
    kind: str                       # "pickup" | "delivery"
    point: Point
    service_s: int = 300
    earliest: Optional[int] = None  # window on service start, seconds from run start
    latest: Optional[int] = None
    label: str = ""
    idx: int = -1                   # matrix index, assigned by Problem


@dataclass
class Job:
    id: str
    reference: str
    delivery: Stop
    pickup: Optional[Stop] = None
    priority: str = "normal"
    weight_g: int = 0
    volume_cm3: Optional[int] = 0   # None = at least one parcel lacks dimensions
    parcels: int = 1
    heaviest_parcel_g: int = 0
    longest_parcel_mm: Optional[int] = None

    @property
    def stops(self) -> list[Stop]:
        return [self.pickup, self.delivery] if self.pickup else [self.delivery]

    @property
    def weight(self) -> int:
        return PRIORITY_WEIGHT.get(self.priority, 2)


@dataclass
class Vehicle:
    id: str
    label: str
    start_s: int = 0
    speed_mps: float = 22 / 3.6
    capacity_weight_g: Optional[int] = None
    capacity_volume_cm3: Optional[int] = None
    capacity_parcels: Optional[int] = None
    max_duration_s: Optional[int] = None
    max_parcel_weight_g: Optional[int] = None
    max_parcel_length_mm: Optional[int] = None


@dataclass
class Problem:
    depot: Point
    jobs: list[Job]
    vehicles: list[Vehicle]
    provider: DistanceProvider
    matrix: list[list[int]] = field(default_factory=list)
    job_by_id: dict[str, Job] = field(default_factory=dict)

    def __post_init__(self) -> None:
        points = [self.depot]
        for job in self.jobs:
            for stop in job.stops:
                stop.idx = len(points)
                points.append(stop.point)
        self.matrix = self.provider.matrix(points)
        self.job_by_id = {j.id: j for j in self.jobs}
        if len(self.job_by_id) != len(self.jobs):
            raise ValueError("job ids must be unique")


@dataclass
class ScheduledStop:
    stop: Stop
    arrival_s: int
    service_start_s: int
    departure_s: int
    wait_s: int
    distance_from_prev_m: int
    travel_s: int
    load_weight_g: int
    load_volume_cm3: int
    load_parcels: int


@dataclass
class RouteEval:
    feasible: bool
    reason: Optional[str] = None
    distance_m: int = 0
    end_s: int = 0
    duration_s: int = 0
    schedule: list[ScheduledStop] = field(default_factory=list)
    return_distance_m: int = 0
    return_travel_s: int = 0
    max_load: tuple[int, int, int] = (0, 0, 0)


@dataclass
class Solution:
    method: str
    routes: dict[str, list[Stop]]
    unassigned: dict[str, str]       # job id -> reason code
    stats: dict = field(default_factory=dict)


# ------------------------------------------------------------- evaluation
def _travel(distance_m: int, v: Vehicle) -> int:
    return int(math.ceil(distance_m / v.speed_mps)) if distance_m else 0


def evaluate(p: Problem, v: Vehicle, stops: Sequence[Stop], *, open_pairs: bool = False,
             detail: bool = False) -> RouteEval:
    """Simulate a route. ``open_pairs`` tolerates picked-up-but-undelivered jobs (construction only)."""
    jobs = p.job_by_id
    picked: set[str] = set()
    delivered: set[str] = set()
    w = vol = par = 0
    for s in stops:
        job = jobs[s.job_id]
        if s.kind == "pickup":
            if s.job_id in picked:
                return RouteEval(False, "duplicate_stop")
            picked.add(s.job_id)
        else:
            if s.job_id in delivered:
                return RouteEval(False, "duplicate_stop")
            delivered.add(s.job_id)
            if job.pickup is None:
                w += job.weight_g
                vol += job.volume_cm3 or 0
                par += job.parcels
            elif s.job_id not in picked:
                return RouteEval(False, "pickup_after_delivery")
    if not open_pairs and picked - delivered:
        return RouteEval(False, "missing_delivery")
    cw, cv, cp = v.capacity_weight_g, v.capacity_volume_cm3, v.capacity_parcels

    def over(a: int, b: int, c: int) -> bool:
        return (cw is not None and a > cw) or (cv is not None and b > cv) or (cp is not None and c > cp)

    if over(w, vol, par):
        return RouteEval(False, "capacity")
    max_w, max_v, max_p = w, vol, par
    t = v.start_s
    prev = 0
    dist = 0
    schedule: list[ScheduledStop] = []
    m = p.matrix
    for s in stops:
        d = m[prev][s.idx]
        travel = _travel(d, v)
        t += travel
        dist += d
        arrival = t
        if s.earliest is not None and t < s.earliest:
            t = s.earliest
        if s.latest is not None and t > s.latest:
            return RouteEval(False, "time_window")
        start = t
        t += s.service_s
        job = jobs[s.job_id]
        if s.kind == "pickup":
            w, vol, par = w + job.weight_g, vol + (job.volume_cm3 or 0), par + job.parcels
            if over(w, vol, par):
                return RouteEval(False, "capacity")
            max_w, max_v, max_p = max(max_w, w), max(max_v, vol), max(max_p, par)
        else:
            w, vol, par = w - job.weight_g, vol - (job.volume_cm3 or 0), par - job.parcels
        if detail:
            schedule.append(ScheduledStop(s, arrival, start, t, start - arrival, d, travel, w, vol, par))
        prev = s.idx
    back = m[prev][0] if stops else 0
    back_s = _travel(back, v)
    t += back_s
    dist += back
    if v.max_duration_s is not None and stops and t - v.start_s > v.max_duration_s:
        return RouteEval(False, "max_duration")
    return RouteEval(True, None, dist, t, (t - v.start_s) if stops else 0, schedule, back, back_s,
                     (max_w, max_v, max_p))


def route_distance(p: Problem, v: Vehicle, stops: Sequence[Stop]) -> Optional[int]:
    ev = evaluate(p, v, stops)
    return ev.distance_m if ev.feasible else None


# ---------------------------------------------------------- compatibility
REASON_TEXT = {
    "no_coordinates": "The address has no coordinates; it cannot be routed until trusted coordinates are added",
    "vehicle_parcel_weight_limit": "A parcel is heavier than any vehicle in this run may carry",
    "vehicle_parcel_length_limit": "A parcel is longer than any vehicle in this run may carry",
    "missing_dimensions": "Parcel dimensions are missing, so volume capacity cannot be verified",
    "capacity": "The shipment alone exceeds the capacity of every vehicle in this run",
    "time_window": "Its time window cannot be met by any vehicle, even on a dedicated route",
    "max_duration": "Even a dedicated route would exceed the maximum route duration",
    "no_vehicles": "No vehicle is available in this run",
    "no_feasible_insertion": "Every route is full: no position satisfies capacity, time windows and route "
                             "duration together with the other assigned stops",
}
_REASON_RANK = ["time_window", "max_duration", "capacity", "missing_dimensions", "vehicle_parcel_length_limit",
                "vehicle_parcel_weight_limit"]


def _vehicle_rejects(job: Job, v: Vehicle) -> Optional[str]:
    if v.max_parcel_weight_g is not None and job.heaviest_parcel_g > v.max_parcel_weight_g:
        return "vehicle_parcel_weight_limit"
    if v.max_parcel_length_mm is not None and job.longest_parcel_mm is not None \
            and job.longest_parcel_mm > v.max_parcel_length_mm:
        return "vehicle_parcel_length_limit"
    if v.capacity_volume_cm3 is not None and job.volume_cm3 is None:
        return "missing_dimensions"
    return None


def compatibility(p: Problem) -> tuple[dict[str, list[Vehicle]], dict[str, str]]:
    compat: dict[str, list[Vehicle]] = {}
    rejected: dict[str, str] = {}
    for job in p.jobs:
        ok: list[Vehicle] = []
        reasons: list[str] = []
        for v in p.vehicles:
            reason = _vehicle_rejects(job, v)
            if reason is None:
                ev = evaluate(p, v, job.stops)
                reason = None if ev.feasible else ev.reason
            if reason is None:
                ok.append(v)
            else:
                reasons.append(reason)
        if ok:
            compat[job.id] = ok
        else:
            rejected[job.id] = "no_vehicles" if not p.vehicles else min(
                reasons, key=lambda r: _REASON_RANK.index(r) if r in _REASON_RANK else 99)
    return compat, rejected


# ------------------------------------------------------------ insertion
def best_insertion(p: Problem, v: Vehicle, route: list[Stop], job: Job, base: Optional[int] = None,
                   max_checks: int = 40) -> Optional[tuple[int, list[Stop]]]:
    """Cheapest feasible insertion of ``job`` into ``route``; returns (added metres, new route)."""
    m = p.matrix
    if base is None:
        base = route_distance(p, v, route)
        if base is None:
            return None
    n = len(route)
    nodes = [0] + [s.idx for s in route] + [0]
    d = job.delivery
    candidates: list[tuple[int, int, int]] = []
    if job.pickup is None:
        for i in range(n + 1):
            a, b = nodes[i], nodes[i + 1]
            candidates.append((m[a][d.idx] + m[d.idx][b] - m[a][b], i, i))
    else:
        pk = job.pickup
        for i in range(n + 1):
            a, b = nodes[i], nodes[i + 1]
            # pickup and delivery adjacent
            candidates.append((m[a][pk.idx] + m[pk.idx][d.idx] + m[d.idx][b] - m[a][b], i, i))
            ins_p = m[a][pk.idx] + m[pk.idx][b] - m[a][b]
            for j in range(i + 1, n + 1):
                c, e = nodes[j], nodes[j + 1]
                candidates.append((ins_p + m[c][d.idx] + m[d.idx][e] - m[c][e], i, j))
    candidates.sort()
    for delta, i, j in candidates[:max_checks]:
        if job.pickup is None:
            new = route[:i] + [d] + route[i:]
        elif i == j:
            new = route[:i] + [job.pickup, d] + route[i:]
        else:
            new = route[:i] + [job.pickup] + route[i:j] + [d] + route[j:]
        cost = route_distance(p, v, new)
        if cost is not None:
            return cost - base, new
    return None


def insert_jobs(p: Problem, routes: dict[str, list[Stop]], pending: Iterable[Job],
                compat: dict[str, list[Vehicle]]) -> list[Job]:
    """Regret-2 insertion of ``pending`` into ``routes`` (mutated). Returns jobs that could not be placed.

    Selection key: highest priority weight, then largest regret (difference between
    the best and second-best vehicle), then cheapest insertion. Per-(job, vehicle)
    best insertions are cached and recomputed only for the route changed last.
    """
    vehicles = {v.id: v for v in p.vehicles}
    pending = list(pending)
    base = {vid: route_distance(p, vehicles[vid], r) or 0 for vid, r in routes.items()}
    cache: dict[tuple[str, str], Optional[tuple[int, list[Stop]]]] = {}
    changed: Optional[str] = None
    while pending:
        best_key = None
        best_choice = None
        for job in pending:
            options = []
            for v in compat.get(job.id, []):
                key = (job.id, v.id)
                if key not in cache or v.id == changed:
                    cache[key] = best_insertion(p, v, routes[v.id], job, base[v.id])
                if cache[key] is not None:
                    options.append((cache[key][0], v.id))
            if not options:
                continue
            options.sort()
            regret = (options[1][0] - options[0][0]) if len(options) > 1 else 10**9
            key = (job.weight, regret, -options[0][0], job.id)
            if best_key is None or key > best_key:
                best_key, best_choice = key, (job, options[0][1])
        if best_choice is None:
            break
        job, vid = best_choice
        delta, new_route = cache[(job.id, vid)]  # type: ignore[misc]
        routes[vid] = new_route
        base[vid] += delta
        pending.remove(job)
        changed = vid
        for k in [k for k in cache if k[0] == job.id]:
            del cache[k]
    return pending


# ---------------------------------------------------------- constructions
def nearest_neighbour(p: Problem, compat: dict[str, list[Vehicle]]) -> Solution:
    """Baseline: fill one vehicle at a time with the nearest stop that keeps the route completable."""
    m = p.matrix
    assigned: set[str] = set()
    routes: dict[str, list[Stop]] = {}
    for v in p.vehicles:
        route: list[Stop] = []
        open_jobs: list[Job] = []
        while True:
            last = route[-1].idx if route else 0
            cands: list[tuple[int, str, Stop, Job]] = []
            for job in p.jobs:
                if job.id in assigned or v not in compat.get(job.id, []):
                    continue
                first = job.pickup or job.delivery
                cands.append((m[last][first.idx], job.id, first, job))
            for job in open_jobs:
                cands.append((m[last][job.delivery.idx], job.id, job.delivery, job))
            if not cands:
                break
            chosen = None
            for _dist, _jid, stop, job in merge_sort(cands, key=lambda c: (c[0], c[1])):
                trial = route + [stop]
                pending_deliveries = [j.delivery for j in open_jobs if j is not job]
                if stop.kind == "pickup":
                    pending_deliveries.append(job.delivery)
                if evaluate(p, v, trial + pending_deliveries).feasible:
                    chosen = (stop, job)
                    break
            if chosen is None:
                break
            stop, job = chosen
            route.append(stop)
            if stop.kind == "pickup":
                open_jobs.append(job)
                assigned.add(job.id)
            else:
                assigned.add(job.id)
                if job in open_jobs:
                    open_jobs.remove(job)
        routes[v.id] = route
    unassigned = {j.id: "no_feasible_insertion" for j in p.jobs if j.id in compat and j.id not in assigned}
    return Solution("nearest_neighbour", routes, unassigned)


def clarke_wright(p: Problem, compat: dict[str, list[Vehicle]]) -> Solution:
    """Parallel Clarke-Wright savings, then best-fit matching of merged routes to vehicles."""
    m = p.matrix
    jobs = [j for j in p.jobs if j.id in compat]
    seqs: dict[int, list[Job]] = {}
    allowed: dict[int, list[Vehicle]] = {}
    route_of: dict[str, int] = {}
    for k, job in enumerate(jobs):
        seqs[k], allowed[k], route_of[job.id] = [job], list(compat[job.id]), k
    savings = []
    for a in jobs:
        end_a = a.delivery.idx
        for b in jobs:
            if a is b:
                continue
            start_b = (b.pickup or b.delivery).idx
            s = m[end_a][0] + m[0][start_b] - m[end_a][start_b]
            if s > 0:
                savings.append((s, a.id, b.id))
    ordered = merge_sort(savings, key=lambda t: (-t[0], t[1], t[2]))
    for _s, a_id, b_id in ordered:
        ra, rb = route_of[a_id], route_of[b_id]
        if ra == rb or seqs[ra][-1].id != a_id or seqs[rb][0].id != b_id:
            continue
        merged = seqs[ra] + seqs[rb]
        stops = [s for j in merged for s in j.stops]
        ok = [v for v in allowed[ra] if v in allowed[rb] and evaluate(p, v, stops).feasible]
        if not ok:
            continue
        seqs[ra], allowed[ra] = merged, ok
        for j in seqs[rb]:
            route_of[j.id] = ra
        del seqs[rb], allowed[rb]
    # Largest (priority-weighted) routes pick first; each takes the tightest vehicle that fits.
    def cap(v: Vehicle) -> tuple:
        return (v.capacity_weight_g or 10**15, v.capacity_volume_cm3 or 10**15, v.capacity_parcels or 10**9, v.id)

    order = sorted(seqs, key=lambda k: (-sum(j.weight for j in seqs[k]), -len(seqs[k]), k))
    routes: dict[str, list[Stop]] = {v.id: [] for v in p.vehicles}
    used: set[str] = set()
    leftovers: list[Job] = []
    for k in order:
        stops = [s for j in seqs[k] for s in j.stops]
        fit = [v for v in sorted(allowed[k], key=cap) if v.id not in used and evaluate(p, v, stops).feasible]
        if fit:
            routes[fit[0].id] = stops
            used.add(fit[0].id)
        else:
            leftovers.extend(seqs[k])
    left = insert_jobs(p, routes, leftovers, compat)
    return Solution("savings", routes, {j.id: "no_feasible_insertion" for j in left})


def regret_insertion(p: Problem, compat: dict[str, list[Vehicle]]) -> Solution:
    routes: dict[str, list[Stop]] = {v.id: [] for v in p.vehicles}
    # Seed order: urgent first, then tightest deadline, via the project's Merge Sort.
    seed = merge_sort([j for j in p.jobs if j.id in compat],
                      key=lambda j: (-j.weight, j.delivery.latest if j.delivery.latest is not None else 10**12, j.id))
    left = insert_jobs(p, routes, seed, compat)
    return Solution("insertion", routes, {j.id: "no_feasible_insertion" for j in left})


# ------------------------------------------------------------ improvement
def _two_opt(p: Problem, v: Vehicle, route: list[Stop], cost: int) -> tuple[list[Stop], int, int]:
    moves = 0
    improved = True
    while improved:
        improved = False
        for i in range(len(route) - 1):
            for j in range(i + 1, len(route)):
                cand = route[:i] + route[i:j + 1][::-1] + route[j + 1:]
                c = route_distance(p, v, cand)
                if c is not None and c < cost:
                    route, cost, moves, improved = cand, c, moves + 1, True
                    break
            if improved:
                break
    return route, cost, moves


def _or_opt(p: Problem, v: Vehicle, route: list[Stop], cost: int) -> tuple[list[Stop], int, int]:
    moves = 0
    improved = True
    while improved:
        improved = False
        for length in (1, 2, 3):
            for i in range(len(route) - length + 1):
                segment, rest = route[i:i + length], route[:i] + route[i + length:]
                for k in range(len(rest) + 1):
                    if k == i:
                        continue
                    cand = rest[:k] + segment + rest[k:]
                    c = route_distance(p, v, cand)
                    if c is not None and c < cost:
                        route, cost, moves, improved = cand, c, moves + 1, True
                        break
                if improved:
                    break
            if improved:
                break
    return route, cost, moves


def improve(p: Problem, sol: Solution, compat: dict[str, list[Vehicle]], *, max_rounds: int = 8,
            time_budget_s: float = 5.0) -> Solution:
    vehicles = {v.id: v for v in p.vehicles}
    routes = {k: list(r) for k, r in sol.routes.items()}
    costs = {k: route_distance(p, vehicles[k], r) or 0 for k, r in routes.items()}
    stats = {"two_opt_moves": 0, "or_opt_moves": 0, "relocate_moves": 0, "rounds": 0, "reinserted": 0}
    deadline = time.perf_counter() + time_budget_s
    unassigned = dict(sol.unassigned)
    for _round in range(max_rounds):
        stats["rounds"] += 1
        changed = False
        for vid in routes:
            r, c, n2 = _two_opt(p, vehicles[vid], routes[vid], costs[vid])
            r, c, n3 = _or_opt(p, vehicles[vid], r, c)
            if n2 or n3:
                routes[vid], costs[vid], changed = r, c, True
                stats["two_opt_moves"] += n2
                stats["or_opt_moves"] += n3
        # inter-route relocation of whole jobs
        for src in list(routes):
            for job_id in list(dict.fromkeys(s.job_id for s in routes[src])):
                job = p.job_by_id[job_id]
                reduced = [s for s in routes[src] if s.job_id != job_id]
                reduced_cost = route_distance(p, vehicles[src], reduced)
                if reduced_cost is None:
                    continue
                best = None
                for v in compat.get(job_id, []):
                    if v.id == src:
                        continue
                    ins = best_insertion(p, v, routes[v.id], job, costs[v.id])
                    if ins and (best is None or ins[0] < best[0]):
                        best = (ins[0], v.id, ins[1])
                if best and reduced_cost + costs[best[1]] + best[0] < costs[src] + costs[best[1]]:
                    routes[src], costs[src] = reduced, reduced_cost
                    routes[best[1]], costs[best[1]] = best[2], costs[best[1]] + best[0]
                    stats["relocate_moves"] += 1
                    changed = True
            if time.perf_counter() > deadline:
                break
        if unassigned:
            left = insert_jobs(p, routes, [p.job_by_id[j] for j in unassigned], compat)
            placed = len(unassigned) - len(left)
            if placed:
                stats["reinserted"] += placed
                changed = True
                costs = {k: route_distance(p, vehicles[k], r) or 0 for k, r in routes.items()}
            unassigned = {j.id: "no_feasible_insertion" for j in left}
        if not changed or time.perf_counter() > deadline:
            break
    stats["time_budget_exhausted"] = time.perf_counter() > deadline
    return Solution(sol.method + "+local_search", routes, unassigned, stats)


# ----------------------------------------------------------------- metrics
def solution_metrics(p: Problem, sol: Solution, rejected: dict[str, str]) -> dict:
    vehicles = {v.id: v for v in p.vehicles}
    per_route = {}
    total_d = total_t = 0
    sums = {"weight": [0, 0], "volume": [0, 0], "parcels": [0, 0]}
    for vid, stops in sol.routes.items():
        v = vehicles[vid]
        ev = evaluate(p, v, stops, detail=True)
        if not ev.feasible:  # pragma: no cover - constructions only keep feasible routes
            raise RuntimeError(f"infeasible route produced for {vid}: {ev.reason}")
        util = {}
        for key, cap, used in (("weight", v.capacity_weight_g, ev.max_load[0]),
                               ("volume", v.capacity_volume_cm3, ev.max_load[1]),
                               ("parcels", v.capacity_parcels, ev.max_load[2])):
            if cap:
                util[key] = round(used / cap * 100, 1)
                if stops:
                    sums[key][0] += used
                    sums[key][1] += cap
        per_route[vid] = {"distance_m": ev.distance_m, "duration_s": ev.duration_s, "stop_count": len(stops),
                          "shipment_count": len({s.job_id for s in stops}),
                          "max_load": {"weight_g": ev.max_load[0], "volume_cm3": ev.max_load[1],
                                       "parcels": ev.max_load[2]},
                          "utilization_pct": util}
        total_d += ev.distance_m
        total_t += ev.duration_s
    assigned = sum(1 for j in p.jobs if any(s.job_id == j.id for r in sol.routes.values() for s in r))
    unassigned = len(p.jobs) - assigned
    return {
        "input_shipments": len(p.jobs), "assigned_shipments": assigned, "unassigned_shipments": unassigned,
        "vehicles": len(p.vehicles), "route_count": sum(1 for r in sol.routes.values() if r),
        "total_distance_m": total_d, "total_duration_s": total_t,
        "capacity_utilization_pct": {k: round(a / c * 100, 1) for k, (a, c) in sums.items() if c},
        "feasibility": "feasible" if unassigned == 0 else ("partial" if assigned else "infeasible"),
        "routes": per_route,
    }


def _objective(p: Problem, sol: Solution) -> tuple[int, int]:
    vehicles = {v.id: v for v in p.vehicles}
    missing = sum(p.job_by_id[j].weight for j in sol.unassigned)
    dist = sum(route_distance(p, vehicles[k], r) or 0 for k, r in sol.routes.items())
    return missing, dist


@dataclass
class OptimizationResult:
    solution: Solution
    metrics: dict
    baseline: Optional[dict]
    comparison: Optional[dict]
    unassigned: dict[str, str]
    candidates: list[dict]
    execution_ms: int


def optimize(p: Problem, method: str = "auto", *, time_budget_s: float = 5.0) -> OptimizationResult:
    if method not in METHODS:
        raise ValueError(f"unknown method {method}")
    started = time.perf_counter()
    compat, rejected = compatibility(p)
    baseline_sol = nearest_neighbour(p, compat)
    baseline_sol.unassigned.update(rejected)
    if method == "nearest_neighbour":
        chosen, candidates = baseline_sol, []
    else:
        builders = {"savings": [clarke_wright], "insertion": [regret_insertion],
                    "auto": [clarke_wright, regret_insertion]}[method]
        budget = time_budget_s / len(builders)
        options = []
        for build in builders:
            sol = improve(p, build(p, compat), compat, time_budget_s=budget)
            sol.unassigned.update(rejected)
            options.append(sol)
        candidates = [{"method": s.method, "unassigned_priority_weight": _objective(p, s)[0],
                       "total_distance_m": _objective(p, s)[1], "local_search": s.stats} for s in options]
        chosen = min(options, key=lambda s: (_objective(p, s), s.method))
    metrics = solution_metrics(p, chosen, rejected)
    baseline = solution_metrics(p, baseline_sol, rejected) if chosen is not baseline_sol else None
    comparison = None
    if baseline is not None:
        bd, cd = baseline["total_distance_m"], metrics["total_distance_m"]
        comparison = {
            "baseline_method": "nearest_neighbour",
            "assigned_delta": metrics["assigned_shipments"] - baseline["assigned_shipments"],
            "distance_delta_m": cd - bd,
            "distance_change_pct": round((cd - bd) / bd * 100, 2) if bd else None,
            "duration_delta_s": metrics["total_duration_s"] - baseline["total_duration_s"],
            "note": "Distances compared only meaningfully when both plans assign the same shipments"
                    if metrics["assigned_shipments"] != baseline["assigned_shipments"] else None,
        }
    return OptimizationResult(chosen, metrics, baseline, comparison, dict(chosen.unassigned), candidates,
                              int((time.perf_counter() - started) * 1000))
