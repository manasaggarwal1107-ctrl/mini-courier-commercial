"""AI-assisted operations (Phase 13): ETA risk, exception triage, analytics questions, forecasts.

Boundary (see docs/architecture/AI_ARCHITECTURE.md):
  data retrieval (this module, tenant-scoped repositories only)
  -> feature preparation (plain dataclasses)
  -> inference (``app/ai/*``: rule-based, deterministic; optional provider only for
     question -> intent mapping, validated)
  -> audit (``ai_audit_records``: requester, input ids, method/provider/version, output)
  -> human approval (``/insights/recommendations/{id}/decision``) for anything with an effect.

Everything runs inside the request's RLS-bound transaction, so a feature can only ever
read the caller's own organization. Each call is metered (``ai_requests``) against the plan.
"""
from __future__ import annotations

import uuid
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from ..ai import eta_risk, forecast as fc, questions, triage as tri
from ..ai.providers import AIProvider, ProviderUnavailable, RulesOnlyProvider
from ..api.framework import Ctx, Result, aware, iso, page_params, paged, utcnow
from ..core.permissions import Permission as P
from ..db.customers import Customer
from ..db.finance import Invoice
from ..db.operations import Courier, Dispatch, Shipment, ShipmentEvent
from ..db.platform import AiAuditRecord
from ..db.routing import DispatchStop
from ..db.tracking import OperationalException
from ..errors import ApiError
from ..repositories.tenant import TenantRepository
from . import commercial

ACTIVE_RUNS = ("assigned", "ready", "in_progress")
OPEN_STOPS = ("pending", "arrived")
_provider: AIProvider = RulesOnlyProvider()


def set_provider(provider: AIProvider) -> None:
    """Test/evaluation hook; production uses app.ai.providers.build_provider() at startup."""
    global _provider
    _provider = provider


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QuestionIn(Strict):
    question: str = Field(min_length=3, max_length=300)


class DecisionIn(Strict):
    decision: str = Field(pattern="^(approve|reject)$")
    note: Optional[str] = Field(default=None, max_length=500)


def _gate(ctx: Ctx) -> TenantRepository:
    commercial.require_feature(ctx, "ai_insights")
    commercial.check_limit(ctx, "ai_requests_per_month")
    ctx.rate_limit(f"ai:{ctx.org_id}:{ctx.user_id}", 120, 3600)
    return TenantRepository(ctx.db, ctx.org_id)


def _audit(ctx: Ctx, feature: str, refs: dict[str, Any], output: dict[str, Any], *, confidence: Optional[str],
           quality: dict[str, Any], action: Optional[str] = None, approval: str = "not_required",
           provider: str = "rules", version: str = "rules-v1") -> AiAuditRecord:
    rec = TenantRepository(ctx.db, ctx.org_id).add(AiAuditRecord(
        feature=feature, requested_by_user_id=ctx.user_id, input_refs=refs, provider=provider, model_version=version,
        output=output, confidence=confidence, data_quality=quality, recommended_action=action,
        approval_status=approval, created_at=utcnow()))
    ctx.db.flush()
    commercial.record_usage(ctx.db, ctx.org_id, "ai_requests", f"ai:{rec.id}")
    return rec


# ----------------------------------------------------------------- ETA risk
def _history(ctx: Ctx, repo: TenantRepository) -> list[float]:
    rows = ctx.db.execute(repo.select(DispatchStop).with_only_columns(DispatchStop.planned_arrival_at, DispatchStop.actual_arrival_at)
                          .where(DispatchStop.status == "completed", DispatchStop.actual_arrival_at.is_not(None))
                          .order_by(DispatchStop.actual_arrival_at.desc()).limit(500)).all()
    return [(aware(a) - aware(p)).total_seconds() for p, a in rows]


def eta_risk_view(ctx: Ctx) -> dict[str, Any]:
    repo = _gate(ctx)
    now = utcnow()
    stmt = repo.select(Dispatch, Dispatch.status.in_(ACTIVE_RUNS))
    if ctx.query.get("dispatch_id"):
        try:
            stmt = stmt.where(Dispatch.id == uuid.UUID(ctx.query["dispatch_id"]))
        except ValueError:
            raise ApiError(422, "validation_error", "dispatch_id must be a UUID") from None
    dispatches = ctx.db.scalars(stmt.order_by(Dispatch.planned_departure_at).limit(50)).all()
    history = _history(ctx, repo)
    items = []
    for d in dispatches:
        stops = ctx.db.scalars(repo.select(DispatchStop, DispatchStop.dispatch_id == d.id,
                                           DispatchStop.status != "superseded").order_by(DispatchStop.sequence)).all()
        done = [s for s in stops if s.status == "completed" and s.actual_arrival_at]
        lateness = (sum((aware(s.actual_arrival_at) - aware(s.planned_arrival_at)).total_seconds() for s in done) / len(done)
                    if done else None)
        open_exc = int(ctx.db.scalar(select(func.count()).select_from(
            repo.select(OperationalException, OperationalException.dispatch_id == d.id,
                        OperationalException.status == "open").subquery())) or 0)
        courier = repo.get(Courier, d.courier_id) if d.courier_id else None
        open_stops = [s for s in stops if s.status in OPEN_STOPS]
        for index, s in enumerate(open_stops):
            shipment = repo.get(Shipment, s.shipment_id)
            window = shipment.delivery_window_end if shipment and s.stop_type == "delivery" else (
                shipment.pickup_window_end if shipment else None)
            result = eta_risk.assess(eta_risk.StopRiskInput(
                now=now, planned_arrival_at=aware(s.planned_arrival_at), window_end=aware(window),
                remaining_stops_before=index, run_started=d.status == "in_progress", run_lateness_s=lateness,
                open_exceptions_on_run=open_exc,
                courier_available=bool(courier and courier.availability in {"available", "assigned", "on_duty"}),
                historical_deviation_s=history))
            items.append({"dispatch_id": str(d.id), "dispatch_reference": d.reference, "stop_id": str(s.id),
                          "sequence": s.sequence, "stop_type": s.stop_type,
                          "tracking_number": shipment.tracking_number if shipment else None,
                          "planned_arrival_at": iso(s.planned_arrival_at), "score": result.score,
                          "category": result.category, "factors": result.factors,
                          "estimated_delay_minutes": list(result.delay_range_minutes) if result.delay_range_minutes else None,
                          "confidence": result.confidence})
    items.sort(key=lambda i: -i["score"])
    quality = {"historical_completed_stops": len(history), "min_history_for_range": eta_risk.MIN_HISTORY,
               "runs_assessed": len(dispatches)}
    summary = {"high": sum(i["category"] == "high" for i in items), "medium": sum(i["category"] == "medium" for i in items),
               "low": sum(i["category"] == "low" for i in items),
               "insufficient_data": sum(i["category"] == "insufficient_data" for i in items)}
    rec = _audit(ctx, "eta_risk", {"dispatch_ids": [str(d.id) for d in dispatches]},
                 {"summary": summary, "top": items[:10]}, confidence="low" if len(history) < eta_risk.MIN_HISTORY else "medium",
                 quality=quality)
    return {"method": eta_risk.METHOD, "method_label": "Transparent rule-based risk score (not a trained model)",
            "generated_at": iso(now), "audit_id": str(rec.id), "summary": summary, "items": items, "data_quality": quality}


# ------------------------------------------------------------------ triage
def triage_exception(ctx: Ctx) -> Result:
    repo = _gate(ctx)
    exc = repo.require(OperationalException, ctx.path_uuid("exception_id"), "exception")
    shipment = repo.get(Shipment, exc.shipment_id) if exc.shipment_id else None
    failed = 0
    if shipment:
        failed = int(ctx.db.scalar(select(func.count()).select_from(repo.select(
            ShipmentEvent, ShipmentEvent.shipment_id == shipment.id, ShipmentEvent.status_to == "delivery_failed").subquery())) or 0)
    others = 0
    if exc.dispatch_id:
        others = int(ctx.db.scalar(select(func.count()).select_from(repo.select(
            OperationalException, OperationalException.dispatch_id == exc.dispatch_id,
            OperationalException.status == "open", OperationalException.id != exc.id).subquery())) or 0)
    s = tri.triage(tri.ExceptionContext(
        exception_type=exc.exception_type, severity=exc.severity, description=exc.description,
        shipment_priority=shipment.priority if shipment else None, shipment_status=shipment.status if shipment else None,
        failed_attempts=failed, hours_open=(utcnow() - aware(exc.created_at)).total_seconds() / 3600,
        other_open_on_run=others, service_type=shipment.service_type if shipment else None))
    output = {"category": s.category, "category_source": s.category_source, "recommended_action": s.recommended_action,
              "priority": s.priority, "factors": s.factors, "evidence": s.evidence, "executable": s.executable,
              "exception_status": exc.status}
    rec = _audit(ctx, "exception_triage", {"exception_id": str(exc.id), "shipment_id": str(shipment.id) if shipment else None},
                 output, confidence=s.confidence, quality={"failed_attempts_known": shipment is not None},
                 action=s.recommended_action, approval="pending" if exc.status == "open" else "not_required")
    return Result({"recommendation_id": str(rec.id), "method": s.method, "confidence": s.confidence,
                   "requires_approval": rec.approval_status == "pending", **output,
                   "safety": "Suggestions never cancel shipments, refund, charge or change financial records."}, 201)


def decide(ctx: Ctx) -> dict[str, Any]:
    """Human decision on a pending recommendation. Only whitelisted, non-financial effects are applied."""
    ctx.require(P.DISPATCH_MANAGE)
    req = ctx.body(DecisionIn)
    repo = TenantRepository(ctx.db, ctx.org_id)
    rec = repo.require(AiAuditRecord, ctx.path_uuid("recommendation_id"), "recommendation", lock=True)
    if rec.approval_status != "pending":
        raise ApiError(409, "already_decided", "This recommendation has already been decided or needs no approval")
    rec.decided_by_user_id, rec.decided_at, rec.decision_note = ctx.user_id, utcnow(), req.note
    if req.decision == "reject":
        rec.approval_status, rec.final_action = "rejected", "none"
    else:
        rec.approval_status = "approved"
        rec.final_action = "advisory_acknowledged"
        if rec.recommended_action in tri.EXECUTABLE_ACTIONS and rec.recommended_action == "resolve_exception":
            exc = repo.get(OperationalException, uuid.UUID(str(rec.input_refs.get("exception_id"))), lock=True)
            if exc is not None and exc.status == "open":
                exc.status, exc.resolved_at, exc.resolved_by_user_id = "resolved", utcnow(), ctx.user_id
                exc.resolution_note = (req.note or "Resolved after reviewing an AI-assisted triage suggestion")[:500]
                rec.final_action = "exception_resolved"
    ctx.audit("ai.recommendation_decided", target_type="ai_audit_record", target_id=rec.id,
              decision=req.decision, final_action=rec.final_action)
    return _record_dict(rec)


# -------------------------------------------------------- analytics questions
def _tz(ctx: Ctx) -> ZoneInfo:
    try:
        return ZoneInfo(ctx.organization.timezone if ctx.organization else "UTC")
    except Exception:
        return ZoneInfo("UTC")


def ask(ctx: Ctx) -> dict[str, Any]:
    repo = _gate(ctx)
    req = ctx.body(QuestionIn)
    parsed = questions.parse(req.question)
    provider_name, provider_version, provider_note = "rules", "rules-v1", None
    if parsed.intent is None and not isinstance(_provider, RulesOnlyProvider):
        try:
            candidate = questions.validate_provider_output(_provider.classify_question(
                req.question, [{"id": i["id"], "label": i["label"]} for i in questions.INTENTS]))
            provider_name, provider_version = _provider.name, _provider.model_version
            if candidate:
                parsed = candidate
            else:
                provider_note = "The assistant's interpretation was not an approved metric and was discarded."
        except (ProviderUnavailable, Exception):   # provider outage never breaks analytics
            provider_note = "The language assistant is unavailable; only rule-based matching was used."
    supported = [{"id": i["id"], "label": i["label"]} for i in questions.INTENTS]
    if parsed.intent is None:
        out = {"supported": False, "message": "That question is not one of the approved analytics questions.",
               "supported_questions": supported, "provider_note": provider_note}
        rec = _audit(ctx, "analytics_question", {"question_length": len(req.question)}, {"supported": False},
                     confidence=None, quality={}, provider=provider_name, version=provider_version)
        return {**out, "audit_id": str(rec.id)}
    intent = next(i for i in questions.INTENTS if i["id"] == parsed.intent)
    ctx.require(intent["permission"])
    tz = _tz(ctx)
    start_local, end_local = questions.period_range(parsed.period, utcnow().astimezone(tz))
    start, end = start_local.astimezone(ZoneInfo("UTC")), end_local.astimezone(ZoneInfo("UTC"))
    answer, completeness = _answer(ctx, repo, parsed.intent, start, end)
    result = {"supported": True, "intent": parsed.intent, "label": intent["label"], "definition": intent["definition"],
              "period": parsed.period, "period_explicit": parsed.period_was_explicit,
              "range": {"start": iso(start), "end": iso(end), "timezone": str(tz)},
              "answer": answer, "data_completeness": completeness, "matched_by": parsed.matched_by,
              "provider_note": provider_note}
    rec = _audit(ctx, "analytics_question", {"intent": parsed.intent, "period": parsed.period},
                 {"intent": parsed.intent, "answer": answer}, confidence="exact" if parsed.matched_by == "rules" else "medium",
                 quality={"notes": completeness}, provider=provider_name, version=provider_version)
    return {**result, "audit_id": str(rec.id)}


def _answer(ctx: Ctx, repo: TenantRepository, intent: str, start: datetime, end: datetime) -> tuple[Any, list[str]]:
    notes: list[str] = []
    count = lambda stmt: int(ctx.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)  # noqa: E731
    if intent == "shipments_delivered":
        return {"value": count(repo.select(Shipment, Shipment.delivered_at >= start, Shipment.delivered_at < end))}, notes
    if intent == "shipments_created":
        return {"value": count(repo.select(Shipment, Shipment.created_at >= start, Shipment.created_at < end,
                                           Shipment.status != "draft"))}, notes
    if intent == "failed_deliveries":
        return {"value": count(repo.select(ShipmentEvent, ShipmentEvent.status_to == "delivery_failed",
                                           ShipmentEvent.occurred_at >= start, ShipmentEvent.occurred_at < end))}, notes
    if intent == "on_time_rate":
        rows = ctx.db.execute(repo.select(Shipment).with_only_columns(Shipment.delivered_at, Shipment.expected_delivery_at)
                              .where(Shipment.delivered_at >= start, Shipment.delivered_at < end)).all()
        with_expected = [(d, e) for d, e in rows if e is not None]
        if len(rows) > len(with_expected):
            notes.append(f"{len(rows) - len(with_expected)} delivered shipment(s) had no expected delivery time and are excluded.")
        on_time = sum(1 for d, e in with_expected if aware(d) <= aware(e))
        return {"value": round(on_time / len(with_expected), 4) if with_expected else None,
                "on_time": on_time, "measured": len(with_expected)}, notes
    if intent == "late_stops_by_dispatch":
        rows = ctx.db.execute(repo.select(DispatchStop).with_only_columns(DispatchStop.dispatch_id, DispatchStop.planned_arrival_at,
                                                                         DispatchStop.actual_arrival_at)
                              .where(DispatchStop.status == "completed", DispatchStop.actual_arrival_at >= start,
                                     DispatchStop.actual_arrival_at < end)).all()
        late = Counter(str(d) for d, p, a in rows if a and aware(a) > aware(p))
        refs = {str(d.id): d.reference for d in ctx.db.scalars(repo.select(Dispatch, Dispatch.id.in_(
            [uuid.UUID(k) for k in late]))).all()} if late else {}
        if not rows:
            notes.append("No completed stops with recorded arrival times in this period.")
        return {"items": [{"dispatch_id": k, "reference": refs.get(k), "late_stops": v} for k, v in late.most_common(10)],
                "stops_measured": len(rows)}, notes
    if intent == "top_customers_by_volume":
        rows = ctx.db.execute(repo.select(Shipment).with_only_columns(Shipment.customer_id, func.count())
                              .where(Shipment.created_at >= start, Shipment.created_at < end,
                                     Shipment.customer_id.is_not(None), Shipment.status != "draft")
                              .group_by(Shipment.customer_id).order_by(func.count().desc()).limit(10)).all()
        names = {c.id: c.name for c in ctx.db.scalars(repo.select(Customer, Customer.id.in_([r[0] for r in rows]))).all()} if rows else {}
        unassigned = count(repo.select(Shipment, Shipment.created_at >= start, Shipment.created_at < end,
                                       Shipment.customer_id.is_(None), Shipment.status != "draft"))
        if unassigned:
            notes.append(f"{unassigned} shipment(s) in the period are not linked to a customer and are not ranked.")
        return {"items": [{"customer_id": str(cid), "name": names.get(cid), "shipments": int(n)} for cid, n in rows]}, notes
    if intent == "outstanding_receivables":
        rows = ctx.db.execute(repo.select(Invoice).with_only_columns(Invoice.currency, func.sum(Invoice.balance_minor), func.count())
                              .where(Invoice.status.in_(("issued", "partially_paid")), Invoice.balance_minor > 0)
                              .group_by(Invoice.currency)).all()
        notes.append("Point-in-time balance; the period does not apply. Amounts are in minor currency units.")
        return {"by_currency": [{"currency": c, "balance_minor": int(b or 0), "invoices": int(n)} for c, b, n in rows]}, notes
    raise ApiError(500, "intent_not_implemented", "Unsupported intent")  # pragma: no cover


# ---------------------------------------------------------------- forecast
def volume_forecast(ctx: Ctx) -> dict[str, Any]:
    repo = _gate(ctx)
    ctx.require(P.ANALYTICS_VIEW)
    tz = _tz(ctx)
    today = utcnow().astimezone(tz).date()
    since = datetime.combine(today - timedelta(days=120), datetime.min.time(), tz)
    created = ctx.db.scalars(repo.select(Shipment).with_only_columns(Shipment.created_at)
                             .where(Shipment.created_at >= since, Shipment.status != "draft")).all()
    counts: dict[date, int] = Counter(aware(c).astimezone(tz).date() for c in created if aware(c).astimezone(tz).date() < today)
    result = fc.forecast_daily(dict(counts), today)
    out = {"status": result.status, "history_days": result.history_days, "method": result.method,
           "points": result.points, "backtest": result.backtest, "note": result.note, "minimum_days": fc.MIN_DAYS}
    rec = _audit(ctx, "volume_forecast", {"history_days": result.history_days}, {"status": result.status, "method": result.method},
                 confidence=None if result.status != "ok" else "low", quality={"history_days": result.history_days})
    return {**out, "audit_id": str(rec.id)}


# ------------------------------------------------------------- audit trail
def _record_dict(r: AiAuditRecord) -> dict[str, Any]:
    return {"id": str(r.id), "feature": r.feature, "created_at": iso(r.created_at), "provider": r.provider,
            "model_version": r.model_version, "confidence": r.confidence, "recommended_action": r.recommended_action,
            "approval_status": r.approval_status, "decided_at": iso(r.decided_at), "final_action": r.final_action,
            "decision_note": r.decision_note, "input_refs": r.input_refs, "output": r.output,
            "requested_by_user_id": str(r.requested_by_user_id) if r.requested_by_user_id else None,
            "decided_by_user_id": str(r.decided_by_user_id) if r.decided_by_user_id else None}


def audit_trail(ctx: Ctx) -> dict[str, Any]:
    repo = TenantRepository(ctx.db, ctx.org_id)
    limit, offset = page_params(ctx)
    stmt = repo.select(AiAuditRecord)
    if ctx.query.get("approval_status"):
        stmt = stmt.where(AiAuditRecord.approval_status == ctx.query["approval_status"])
    rows = ctx.db.scalars(stmt.order_by(AiAuditRecord.created_at.desc()).limit(limit).offset(offset)).all()
    return paged([_record_dict(r) for r in rows], repo.count(stmt), limit, offset)
