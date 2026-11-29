"""Calendar periods interpreted in an organization's IANA timezone (Phase 10).

All returned boundaries are timezone-aware UTC datetimes forming half-open
intervals ``[start, end)``. "Complete" periods end in the past; an incomplete
period (today, this month, a custom range reaching into the future) is truncated
at *now*, and its comparison period is truncated to the SAME elapsed length, so
a partial month is never compared with a whole month.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PRESETS = ("today", "yesterday", "last_7_days", "last_30_days", "this_month", "previous_month", "custom")
MAX_CUSTOM_DAYS = 366


class PeriodError(ValueError):
    pass


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


@dataclass(frozen=True)
class Period:
    preset: str
    timezone: str
    start: datetime          # UTC, inclusive
    end: datetime            # UTC, exclusive (already truncated at now when incomplete)
    nominal_end: datetime    # UTC end of the calendar period before truncation
    complete: bool
    previous_start: datetime
    previous_end: datetime
    local_start: date
    local_end: date          # inclusive last local day of the nominal period

    def as_dict(self) -> dict:
        iso = lambda d: d.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")  # noqa: E731
        return {"preset": self.preset, "timezone": self.timezone, "start": iso(self.start), "end": iso(self.end),
                "nominal_end": iso(self.nominal_end), "complete": self.complete,
                "local_start": self.local_start.isoformat(), "local_end": self.local_end.isoformat(),
                "previous": {"start": iso(self.previous_start), "end": iso(self.previous_end)},
                "comparison_basis": "full previous period" if self.complete else
                "previous period truncated to the same elapsed time"}


def _midnight(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=tz).astimezone(timezone.utc)


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _add_month(day: date, months: int) -> date:
    y, m = divmod(day.month - 1 + months, 12)
    return date(day.year + y, m + 1, 1)


def resolve(preset: str, tz_name: str | None, now: datetime, *, start_date: str | None = None,
            end_date: str | None = None) -> Period:
    if preset not in PRESETS:
        raise PeriodError(f"period must be one of: {', '.join(PRESETS)}")
    tz = zone(tz_name)
    today = now.astimezone(tz).date()
    if preset == "today":
        s, e = today, today
    elif preset == "yesterday":
        s = e = today - timedelta(days=1)
    elif preset == "last_7_days":
        s, e = today - timedelta(days=6), today
    elif preset == "last_30_days":
        s, e = today - timedelta(days=29), today
    elif preset == "this_month":
        s, e = _month_start(today), _add_month(today, 1) - timedelta(days=1)
    elif preset == "previous_month":
        s = _add_month(_month_start(today), -1)
        e = _month_start(today) - timedelta(days=1)
    else:
        try:
            s, e = date.fromisoformat(start_date or ""), date.fromisoformat(end_date or "")
        except ValueError:
            raise PeriodError("custom periods need start_date and end_date as YYYY-MM-DD") from None
        if e < s:
            raise PeriodError("end_date cannot be before start_date")
        if (e - s).days + 1 > MAX_CUSTOM_DAYS:
            raise PeriodError(f"custom periods are limited to {MAX_CUSTOM_DAYS} days")
    start, nominal_end = _midnight(s, tz), _midnight(e + timedelta(days=1), tz)
    now_utc = now.astimezone(timezone.utc)
    complete = nominal_end <= now_utc
    end = nominal_end if complete else max(start, now_utc)
    if preset in {"this_month", "previous_month"}:
        prev_start = _midnight(_add_month(s, -1), tz)
        prev_nominal_end = start
    else:
        prev_start = _midnight(s - (e - s) - timedelta(days=1), tz)
        prev_nominal_end = start
    prev_end = prev_nominal_end if complete else min(prev_nominal_end, prev_start + (end - start))
    return Period(preset, str(tz.key), start, end, nominal_end, complete, prev_start, prev_end, s, e)


def local_day_start(now: datetime, tz_name: str | None) -> datetime:
    tz = zone(tz_name)
    return _midnight(now.astimezone(tz).date(), tz)
