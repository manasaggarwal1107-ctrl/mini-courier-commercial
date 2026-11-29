"""ETA delay-risk assessment (Phase 13) - TRANSPARENT RULE-BASED SCORING, not a trained model.

Why rules: a trained model needs a meaningful history of completed stops with planned vs
actual times per organization; new tenants have none, and no real operational history
exists in this repository. The scorer therefore combines explicit, documented factors,
reports each factor's contribution, and estimates a delay range ONLY from the
organization's own observed lateness when enough completed stops exist (>= MIN_HISTORY).

Inputs (all from the caller's own tenant data): planned arrival of the next open stop,
current time, the run's observed lateness so far, the organization's historical arrival
deviations, remaining stop count, time-window end, open exceptions on the run, courier
availability, and whether the run has started.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from statistics import quantiles
from typing import Optional

METHOD = "rule_based_v1"
MIN_HISTORY = 20


@dataclass
class StopRiskInput:
    now: datetime
    planned_arrival_at: datetime
    window_end: Optional[datetime]
    remaining_stops_before: int                  # open stops scheduled before this one
    run_started: bool
    run_lateness_s: Optional[float]              # mean (actual - planned) arrival of this run's completed stops
    open_exceptions_on_run: int
    courier_available: bool
    historical_deviation_s: list[float] = field(default_factory=list)   # org history: actual - planned arrival


@dataclass
class RiskAssessment:
    score: int
    category: str                                # low | medium | high | insufficient_data
    factors: list[dict]
    delay_range_minutes: Optional[tuple[int, int]]
    confidence: str                              # low | medium
    data_quality: dict
    method: str = METHOD


def assess(inp: StopRiskInput) -> RiskAssessment:
    factors: list[dict] = []

    def add(name: str, points: int, evidence: str) -> None:
        if points:
            factors.append({"factor": name, "points": points, "evidence": evidence})

    slack_s = (inp.planned_arrival_at - inp.now).total_seconds()
    projected_late_s = (inp.run_lateness_s or 0.0) - slack_s if inp.run_lateness_s is not None else -slack_s
    if slack_s < 0:
        add("planned_arrival_passed", 40, f"planned arrival was {int(-slack_s // 60)} min ago")
    if inp.run_lateness_s is not None and inp.run_lateness_s > 300:
        add("run_running_late", min(30, int(inp.run_lateness_s // 300) * 5),
            f"completed stops on this run averaged {int(inp.run_lateness_s // 60)} min late")
    # Projected arrival = the later of now and the planned arrival, shifted by the run's observed lateness.
    projected = max(inp.now, inp.planned_arrival_at).timestamp() + max(0.0, inp.run_lateness_s or 0.0)
    if inp.window_end is not None:
        window_slack = inp.window_end.timestamp() - projected
        if window_slack < 0:
            add("time_window_missed", 35, "projected arrival is after the delivery window closes")
        elif window_slack < 1800:
            add("time_window_tight", 15, f"{int(window_slack // 60)} min of window slack remain")
    if inp.remaining_stops_before >= 8:
        add("many_stops_ahead", 10, f"{inp.remaining_stops_before} open stops are scheduled first")
    elif inp.remaining_stops_before >= 4:
        add("several_stops_ahead", 5, f"{inp.remaining_stops_before} open stops are scheduled first")
    if inp.open_exceptions_on_run:
        add("open_exceptions", min(20, 10 * inp.open_exceptions_on_run), f"{inp.open_exceptions_on_run} open exception(s) on the run")
    if not inp.courier_available:
        add("courier_unavailable", 25, "the assigned courier is not marked available/on duty")
    if not inp.run_started and slack_s < 3600:
        add("run_not_started", 15, "the run has not started and the stop is due within an hour")

    score = min(100, sum(f["points"] for f in factors))
    history = sorted(inp.historical_deviation_s)
    quality = {"historical_completed_stops": len(history), "min_history_for_range": MIN_HISTORY,
               "run_has_actuals": inp.run_lateness_s is not None}
    delay_range = None
    if len(history) >= MIN_HISTORY:
        q = quantiles(history, n=10)                  # deciles of observed deviation
        base = max(0.0, projected_late_s)
        low, high = max(0.0, base + q[1]), max(0.0, base + q[8])
        delay_range = (int(low // 60), int(-(-high // 60)))
        confidence = "medium"
    else:
        confidence = "low"
    if not factors and inp.run_lateness_s is None and len(history) < MIN_HISTORY and slack_s > 3600:
        category = "insufficient_data"
    else:
        category = "high" if score >= 50 else "medium" if score >= 20 else "low"
    return RiskAssessment(score, category, sorted(factors, key=lambda f: -f["points"]), delay_range, confidence, quality)
