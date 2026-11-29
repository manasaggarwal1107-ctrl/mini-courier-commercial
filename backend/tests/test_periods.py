"""Unit tests for organization-timezone calendar periods (app.domain.periods)."""
from datetime import datetime, timedelta, timezone

import pytest

from app.domain.periods import PeriodError, resolve

UTC = timezone.utc


def test_today_uses_the_organization_timezone():
    now = datetime(2026, 3, 10, 20, 0, tzinfo=UTC)            # 01:30 on 11 March in India
    p = resolve("today", "Asia/Kolkata", now)
    assert p.local_start.isoformat() == "2026-03-11"
    assert p.start == datetime(2026, 3, 10, 18, 30, tzinfo=UTC)  # local midnight in UTC
    assert p.end == now and not p.complete
    # Comparison: yesterday truncated to the same 1.5 h elapsed.
    assert p.previous_start == datetime(2026, 3, 9, 18, 30, tzinfo=UTC)
    assert p.previous_end - p.previous_start == p.end - p.start


def test_yesterday_and_last_7_days_are_complete_or_truncated():
    now = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
    y = resolve("yesterday", "UTC", now)
    assert (y.start, y.end, y.complete) == (datetime(2026, 3, 9, tzinfo=UTC), datetime(2026, 3, 10, tzinfo=UTC), True)
    assert y.previous_start == datetime(2026, 3, 8, tzinfo=UTC) and y.previous_end == y.start
    w = resolve("last_7_days", "UTC", now)
    assert w.start == datetime(2026, 3, 4, tzinfo=UTC) and w.local_end.isoformat() == "2026-03-10"
    assert w.previous_start == datetime(2026, 2, 25, tzinfo=UTC)
    assert w.previous_end - w.previous_start == w.end - w.start   # 6.5 days each


def test_this_month_is_compared_with_the_same_elapsed_part_of_last_month():
    now = datetime(2026, 3, 10, 0, 0, tzinfo=UTC)
    p = resolve("this_month", "UTC", now)
    assert p.start == datetime(2026, 3, 1, tzinfo=UTC) and p.nominal_end == datetime(2026, 4, 1, tzinfo=UTC)
    assert p.end == now and not p.complete
    assert p.previous_start == datetime(2026, 2, 1, tzinfo=UTC)
    assert p.previous_end == datetime(2026, 2, 10, tzinfo=UTC)   # 9 days, not the whole of February
    assert p.as_dict()["comparison_basis"].startswith("previous period truncated")


def test_previous_month_is_complete_and_compares_whole_months():
    p = resolve("previous_month", "UTC", datetime(2026, 3, 10, tzinfo=UTC))
    assert (p.start, p.end, p.complete) == (datetime(2026, 2, 1, tzinfo=UTC), datetime(2026, 3, 1, tzinfo=UTC), True)
    assert (p.previous_start, p.previous_end) == (datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC))


def test_custom_range_and_validation():
    p = resolve("custom", "UTC", datetime(2026, 3, 10, tzinfo=UTC), start_date="2026-01-01", end_date="2026-01-31")
    assert p.end == datetime(2026, 2, 1, tzinfo=UTC) and p.previous_start == datetime(2025, 12, 1, tzinfo=UTC)
    for kwargs in ({"start_date": "2026-02-01", "end_date": "2026-01-01"}, {"start_date": "x", "end_date": "y"},
                   {"start_date": "2024-01-01", "end_date": "2026-01-01"}):
        with pytest.raises(PeriodError):
            resolve("custom", "UTC", datetime(2026, 3, 10, tzinfo=UTC), **kwargs)
    with pytest.raises(PeriodError):
        resolve("fortnight", "UTC", datetime(2026, 3, 10, tzinfo=UTC))


def test_daylight_saving_day_has_23_hours():
    # US clocks spring forward on 8 March 2026.
    p = resolve("custom", "America/New_York", datetime(2026, 4, 1, tzinfo=UTC), start_date="2026-03-08",
                end_date="2026-03-08")
    assert p.end - p.start == timedelta(hours=23)


def test_unknown_timezone_falls_back_to_utc():
    p = resolve("today", "Not/AZone", datetime(2026, 3, 10, 12, tzinfo=UTC))
    assert p.timezone == "UTC"
