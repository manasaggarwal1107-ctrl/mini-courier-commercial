"""Daily shipment-volume forecasting with honest baselines (Phase 13).

Implemented only as simple, explainable baselines because no real multi-month operating
history exists: (a) seasonal-naive (same weekday last week), (b) trailing 28-day mean
per weekday. The forecast is produced only when at least MIN_DAYS days of history exist;
otherwise the response says so. Every forecast reports a backtest on the most recent
7 days (MAE for each baseline and for a naive "yesterday" reference) so users can judge it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from statistics import mean
from typing import Optional

MIN_DAYS = 28
HORIZON = 7


@dataclass
class Forecast:
    status: str                                # ok | insufficient_history
    history_days: int
    method: Optional[str] = None
    points: Optional[list[dict]] = None
    backtest: Optional[dict] = None
    note: str = ""


def _weekday_mean(series: list[tuple[date, int]], target: date, window: int = 28) -> float:
    vals = [v for d, v in series if d.weekday() == target.weekday() and target - timedelta(days=window) <= d < target]
    return mean(vals) if vals else 0.0


def _seasonal_naive(series: dict[date, int], target: date) -> float:
    return float(series.get(target - timedelta(days=7), 0))


def forecast_daily(counts: dict[date, int], today: date) -> Forecast:
    """``counts``: shipments created per local day (missing days = 0) up to and excluding ``today``."""
    if not counts:
        return Forecast("insufficient_history", 0, note=f"Forecasts need at least {MIN_DAYS} days of shipment history.")
    start = min(counts)
    days = [(start + timedelta(days=i)) for i in range((today - start).days)]
    series = [(d, counts.get(d, 0)) for d in days]
    if len(series) < MIN_DAYS:
        return Forecast("insufficient_history", len(series),
                        note=f"{len(series)} day(s) of history; forecasts need at least {MIN_DAYS}.")
    full = dict(series)
    test_days = days[-7:]
    errors = {"seasonal_naive": [], "weekday_mean_28d": [], "yesterday": []}
    for d in test_days:
        actual = full[d]
        errors["seasonal_naive"].append(abs(actual - _seasonal_naive(full, d)))
        errors["weekday_mean_28d"].append(abs(actual - _weekday_mean(series, d)))
        errors["yesterday"].append(abs(actual - full.get(d - timedelta(days=1), 0)))
    mae = {k: round(mean(v), 2) for k, v in errors.items()}
    best = min(("seasonal_naive", "weekday_mean_28d"), key=lambda k: mae[k])
    points = []
    for i in range(HORIZON):
        target = today + timedelta(days=i)
        value = _seasonal_naive(full, target) if best == "seasonal_naive" and i < 7 else _weekday_mean(series, target)
        points.append({"date": target.isoformat(), "forecast": round(value, 1),
                       "range": [max(0.0, round(value - mae[best], 1)), round(value + mae[best], 1)]})
    return Forecast("ok", len(series), best, points, {"window_days": 7, "mae": mae, "selected": best},
                    note="Baseline statistical forecast, not a trained model. Range = +/- backtest MAE.")
