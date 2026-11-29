"""Controlled natural-language analytics (Phase 13).

A question is mapped to ONE intent from an approved catalogue plus ONE approved period.
Each intent is answered by a fixed, parameterised, tenant-scoped query written by
developers (``app/services/insights.py``). No SQL is ever generated from text, by a
model or otherwise. Unrecognised questions are answered with "not supported" and the
list of supported questions - never with an invented number.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

INTENTS: list[dict] = [
    # Order matters: the first matching intent wins, so more specific intents come first.
    {"id": "failed_deliveries", "label": "Failed delivery attempts", "permission": "analytics.view",
     "definition": "Count of shipment events entering delivery_failed in the period.",
     "patterns": [r"\bfail(ed|ures?)\b.*\bdeliver", r"\bdeliver\w*\b.*\bfail"]},
    {"id": "shipments_delivered", "label": "Shipments delivered", "permission": "analytics.view",
     "definition": "Count of shipments whose delivered_at falls in the period.",
     "patterns": [r"\bdeliver(ed|ies)\b.*\b(how many|count|number)|\b(how many|count|number)\b.*\bdeliver(ed|ies)\b"]},
    {"id": "shipments_created", "label": "Shipments created", "permission": "analytics.view",
     "definition": "Count of shipments created in the period (drafts excluded).",
     "patterns": [r"\b(how many|count|number)\b.*\b(shipments?|orders?)\b.*\b(created|booked|new)\b",
                  r"\b(new|created|booked) shipments?\b"]},
    {"id": "on_time_rate", "label": "On-time delivery rate", "permission": "analytics.view",
     "definition": "Delivered shipments with an expected delivery time that were delivered on or before it, "
                   "divided by delivered shipments with an expected delivery time.",
     "patterns": [r"\bon[- ]time\b", r"\bpunctual"]},
    {"id": "late_stops_by_dispatch", "label": "Runs with the most late stops", "permission": "analytics.view",
     "definition": "Per dispatch run: completed stops whose actual arrival was after the planned arrival "
                   "(stops completed in the period).",
     "patterns": [r"\b(routes?|runs?|dispatch(es)?)\b.*\b(delay|late|delayed)", r"\b(delay|late|delayed)\b.*\b(routes?|runs?)\b"]},
    {"id": "top_customers_by_volume", "label": "Customers with the highest shipment volume", "permission": "customers.view",
     "definition": "Customers ranked by number of shipments created in the period (top 10).",
     "patterns": [r"\b(top|highest|most|biggest|largest)\b.*\bcustomers?\b", r"\bcustomers?\b.*\b(most|highest|volume)\b"]},
    {"id": "outstanding_receivables", "label": "Outstanding receivables", "permission": "billing.view",
     "definition": "Sum of balance_minor of issued (not void) invoices, per currency, at the time of asking. "
                   "The period does not apply.",
     "patterns": [r"\breceivables?\b", r"\boutstanding\b.*\b(balance|invoices?|amount)", r"\b(unpaid|owed|owing)\b"]},
]
INTENT_IDS = {i["id"] for i in INTENTS}

PERIODS = {
    "today": r"\btoday\b", "yesterday": r"\byesterday\b", "this_week": r"\bthis week\b", "last_week": r"\blast week\b",
    "this_month": r"\bthis month\b", "last_month": r"\blast month\b", "last_7_days": r"\b(last|past) 7 days\b",
    "last_30_days": r"\b(last|past) 30 days\b", "this_year": r"\bthis year\b",
}
DEFAULT_PERIOD = "last_30_days"


@dataclass
class ParsedQuestion:
    intent: Optional[str]
    period: str
    period_was_explicit: bool
    matched_by: str               # rules | provider | none


def parse(question: str) -> ParsedQuestion:
    text = " ".join(question.lower().split())
    intent = next((i["id"] for i in INTENTS if any(re.search(p, text) for p in i["patterns"])), None)
    period = next((pid for pid, pattern in PERIODS.items() if re.search(pattern, text)), None)
    return ParsedQuestion(intent, period or DEFAULT_PERIOD, period is not None, "rules" if intent else "none")


def validate_provider_output(out: object) -> Optional[ParsedQuestion]:
    """Accept a provider's mapping only if it names a catalogue intent and an approved period."""
    if not isinstance(out, dict):
        return None
    intent, period = out.get("intent"), out.get("period") or DEFAULT_PERIOD
    if intent not in INTENT_IDS or period not in PERIODS:
        return None
    return ParsedQuestion(str(intent), str(period), "period" in out, "provider")


def period_range(period: str, now_local: datetime) -> tuple[datetime, datetime]:
    """[start, end) in the organization's local time."""
    day = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "today":
        return day, now_local
    if period == "yesterday":
        return day - timedelta(days=1), day
    if period == "this_week":
        return day - timedelta(days=day.weekday()), now_local
    if period == "last_week":
        start = day - timedelta(days=day.weekday() + 7)
        return start, start + timedelta(days=7)
    if period == "this_month":
        return day.replace(day=1), now_local
    if period == "last_month":
        end = day.replace(day=1)
        return (end - timedelta(days=1)).replace(day=1), end
    if period == "last_7_days":
        return now_local - timedelta(days=7), now_local
    if period == "this_year":
        return day.replace(month=1, day=1), now_local
    return now_local - timedelta(days=30), now_local
