"""Delivery exception triage (Phase 13) - rule-based suggestions for a HUMAN operator.

Given an open operational exception and its authorised context, suggest a category,
likely contributing factors, a next action, an escalation priority and the evidence used.
Only one suggested action has a system effect when a human approves it -
``resolve_exception`` (records the resolution with the approver as actor). Everything
else is advisory. The triage NEVER cancels shipments, issues refunds, charges customers
or changes financial records.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

METHOD = "rule_based_v1"
EXECUTABLE_ACTIONS = ("resolve_exception",)
ADVISORY_ACTIONS = ("contact_recipient", "reschedule_delivery", "verify_address", "inspect_parcel",
                    "dispatch_replacement_vehicle", "return_to_sender_review", "escalate_to_manager", "monitor")

_KEYWORDS = [
    ("address_issue", r"\b(address|wrong (house|building|street)|cannot find|not found|gate code|postcode)\b"),
    ("recipient_unavailable", r"\b(no one|nobody|not home|not available|unavailable|no answer|(shop|office|store|business) (was |is )?closed)\b"),
    ("damaged", r"\b(damag|broken|crushed|leak|torn|wet)\w*"),
    ("vehicle_issue", r"\b(flat tyre|flat tire|breakdown|broke down|engine|vehicle|van|accident|fuel)\b"),
    ("refused", r"\b(refus|rejected|declined|did not accept)\w*"),
    ("delay", r"\b(traffic|late|delay|stuck|jam|weather|road closed)\w*"),
]

_ACTION = {
    "address_issue": ("verify_address", "medium"),
    "recipient_unavailable": ("reschedule_delivery", "low"),
    "damaged": ("inspect_parcel", "high"),
    "vehicle_issue": ("dispatch_replacement_vehicle", "high"),
    "refused": ("return_to_sender_review", "medium"),
    "delay": ("contact_recipient", "medium"),
    "delivery_failed": ("reschedule_delivery", "medium"),
    "other": ("escalate_to_manager", "medium"),
}


@dataclass
class ExceptionContext:
    exception_type: str
    severity: str
    description: str
    shipment_priority: Optional[str] = None
    shipment_status: Optional[str] = None
    failed_attempts: int = 0
    hours_open: float = 0.0
    other_open_on_run: int = 0
    service_type: Optional[str] = None


@dataclass
class TriageSuggestion:
    category: str
    category_source: str                  # reported_type | description_keywords
    recommended_action: str
    priority: str                         # low | medium | high | urgent
    factors: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    executable: bool = False
    confidence: str = "low"
    method: str = METHOD


def triage(ctx: ExceptionContext) -> TriageSuggestion:
    text = (ctx.description or "").lower()
    matched = [cat for cat, pattern in _KEYWORDS if re.search(pattern, text)]
    evidence = [f"reported type: {ctx.exception_type}", f"reported severity: {ctx.severity}"]
    if ctx.exception_type not in ("other", "delivery_failed"):
        category, source = ctx.exception_type, "reported_type"
        confidence = "medium" if (not matched or ctx.exception_type in matched) else "low"
    elif matched:
        category, source = matched[0], "description_keywords"
        evidence.append(f"description mentions: {', '.join(matched)}")
        confidence = "low" if len(matched) > 1 else "medium"
    else:
        category, source, confidence = ctx.exception_type, "reported_type", "low"
    action, priority = _ACTION.get(category, ("escalate_to_manager", "medium"))
    factors: list[str] = []
    if ctx.failed_attempts >= 2:
        factors.append(f"{ctx.failed_attempts} failed delivery attempts")
        action, priority = ("return_to_sender_review", "high") if category in {"recipient_unavailable", "address_issue"} else (action, priority)
    if ctx.shipment_priority == "urgent" or ctx.service_type == "same_day":
        factors.append("urgent / same-day shipment")
        priority = _bump(priority)
    if ctx.severity == "high":
        factors.append("reported as high severity")
        priority = _bump(priority)
    if ctx.hours_open >= 24:
        factors.append(f"open for {int(ctx.hours_open)} h")
        priority = _bump(priority)
    if ctx.other_open_on_run >= 2:
        factors.append(f"{ctx.other_open_on_run} other open exceptions on the same run")
    if ctx.shipment_status in {"delivered", "cancelled", "returned"}:
        factors.append(f"shipment is already {ctx.shipment_status}")
        action, priority = "resolve_exception", "low"
    return TriageSuggestion(category, source, action, priority, factors, evidence, action in EXECUTABLE_ACTIONS, confidence)


def _bump(priority: str) -> str:
    order = ["low", "medium", "high", "urgent"]
    return order[min(len(order) - 1, order.index(priority) + 1)]
