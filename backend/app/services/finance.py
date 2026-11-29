"""Pricing, invoicing, credit notes, manual payments and allocations (Phase 09).

Rules worth knowing:
* No currency conversion exists. A customer bills in one currency; charges,
  invoices, payments and allocations must all match it or are rejected.
* A ``shipment_charges`` row is the immutable pricing snapshot (rate card values
  copied into ``rate_card_snapshot``). Changing a rate card never rewrites it.
* Invoices are built only from real charges. Draft invoices reserve their
  charges; issuing allocates a gap-free number under a row lock and freezes the
  invoice. Corrections after issue use credit notes or void (when unpaid).
* Payments are MANUAL records (``source='manual'``) - never presented as gateway
  transactions. Unallocated money stays on the payment as an unapplied balance
  that can be allocated later or refunded.
"""
from __future__ import annotations

import io
import uuid
from datetime import date, timedelta
from typing import Any, Optional

from sqlalchemy import func, or_, select

from ..api.framework import Ctx, Result, iso, page_params, paged, utcnow
from ..api.idempotency import header_key, run_idempotent
from ..db.customers import Customer
from ..db.finance import (CreditNote, DocumentSequence, Invoice, InvoiceLine, InvoiceLineTax, Payment,
                          PaymentAllocation, PricingZone, PricingZoneRule, RateCard, Refund, ShipmentCharge, TaxRate,
                          TaxRateComponent)
from ..db.operations import Address, Shipment, ShipmentParcel
from ..domain.periods import zone
from ..domain.pricing import (ParcelInput, PricingError, RateCardInput, TaxComponent, allocate_tax_share, price,
                              taxes)
from ..errors import ApiError
from ..repositories.tenant import TenantRepository
from ..routing.geo import HaversineEstimator, Point
from ..schemas.finance import (AllocationIn, AllocationRequest, CreditNoteCreate, InvoiceCreate, InvoiceIssue,
                               PaymentCreate, QuoteRequest, RateCardIn, RateCardUpdate, RefundCreate, TaxRateIn,
                               TaxRateUpdate, VoidRequest, ZoneIn)
from .portal import portal

OPEN_INVOICE = ("issued", "partially_paid")
UNPRICEABLE = ("draft", "requested", "cancelled")
MINOR_EXPONENT = {"JPY": 0, "KRW": 0, "VND": 0, "CLP": 0, "ISK": 0, "BHD": 3, "KWD": 3, "OMR": 3, "JOD": 3, "TND": 3}


def _repo(ctx: Ctx) -> TenantRepository:
    return TenantRepository(ctx.db, ctx.org_id)


def today(ctx: Ctx) -> date:
    return utcnow().astimezone(zone(ctx.organization.timezone if ctx.organization else None)).date()


def money(minor: int, currency: str) -> str:
    exp = MINOR_EXPONENT.get(currency, 2)
    sign = "-" if minor < 0 else ""
    whole, frac = divmod(abs(minor), 10 ** exp)
    return f"{sign}{currency} {whole:,}" + (f".{frac:0{exp}d}" if exp else "")


# ======================================================================= tax
def tax_rate_dict(repo: TenantRepository, r: TaxRate) -> dict[str, Any]:
    comps = repo.db.scalars(repo.select(TaxRateComponent, TaxRateComponent.tax_rate_id == r.id)
                            .order_by(TaxRateComponent.sequence)).all()
    return {"id": str(r.id), "code": r.code, "name": r.name, "description": r.description, "active": r.active,
            "total_rate_bps": sum(c.rate_bps for c in comps),
            "components": [{"name": c.name, "rate_bps": c.rate_bps} for c in comps]}


def list_tax_rates(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    return {"items": [tax_rate_dict(repo, r) for r in ctx.db.scalars(repo.select(TaxRate).order_by(TaxRate.code))]}


def create_tax_rate(ctx: Ctx) -> Result:
    req = ctx.body(TaxRateIn)
    repo = _repo(ctx)
    if ctx.db.scalar(repo.select(TaxRate, TaxRate.code == req.code)) is not None:
        raise ApiError(409, "tax_code_taken", "A tax rate with this code exists; create a new code to change rates")
    rate = repo.add(TaxRate(id=uuid.uuid4(), code=req.code, name=req.name, description=req.description))
    ctx.db.flush()
    for i, c in enumerate(req.components, start=1):
        repo.add(TaxRateComponent(tax_rate_id=rate.id, sequence=i, name=c.name, rate_bps=c.rate_bps))
    ctx.db.flush()
    ctx.audit("tax_rate.created", target_type="tax_rate", target_id=rate.id, code=rate.code)
    return Result(tax_rate_dict(repo, rate), 201)


def update_tax_rate(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(TaxRateUpdate)
    repo = _repo(ctx)
    rate = repo.require(TaxRate, ctx.path_uuid("tax_rate_id"), "tax_rate", lock=True)
    for key, value in req.model_dump(exclude_unset=True).items():
        if value is not None or key == "description":
            setattr(rate, key, value)
    ctx.audit("tax_rate.updated", target_type="tax_rate", target_id=rate.id)
    return tax_rate_dict(repo, rate)


# ===================================================================== zones
def zone_dict(repo: TenantRepository, z: PricingZone) -> dict[str, Any]:
    rules = repo.db.scalars(repo.select(PricingZoneRule, PricingZoneRule.zone_id == z.id)).all()
    return {"id": str(z.id), "code": z.code, "name": z.name,
            "rules": [{"country_code": r.country_code, "region": r.region, "city": r.city,
                       "postal_prefix": r.postal_prefix} for r in rules]}


def list_zones(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    return {"items": [zone_dict(repo, z) for z in ctx.db.scalars(repo.select(PricingZone).order_by(PricingZone.code))]}


def create_zone(ctx: Ctx) -> Result:
    req = ctx.body(ZoneIn)
    repo = _repo(ctx)
    if ctx.db.scalar(repo.select(PricingZone, PricingZone.code == req.code)) is not None:
        raise ApiError(409, "zone_code_taken", "A zone with this code already exists")
    z = repo.add(PricingZone(id=uuid.uuid4(), code=req.code, name=req.name))
    ctx.db.flush()
    for rule in req.rules:
        repo.add(PricingZoneRule(zone_id=z.id, **rule.model_dump()))
    ctx.db.flush()
    ctx.audit("pricing_zone.created", target_type="pricing_zone", target_id=z.id)
    return Result(zone_dict(repo, z), 201)


def match_zone(repo: TenantRepository, address: Address) -> Optional[PricingZone]:
    best: tuple[int, str, PricingZone] | None = None
    rows = repo.db.execute(select(PricingZoneRule, PricingZone).join(
        PricingZone, (PricingZone.id == PricingZoneRule.zone_id) & (PricingZone.organization_id == PricingZoneRule.organization_id))
        .where(PricingZoneRule.organization_id == repo.organization_id,
               PricingZoneRule.country_code == address.country_code)).all()
    for rule, z in rows:
        score = 1
        if rule.region:
            if (address.region or "").strip().lower() != rule.region.strip().lower():
                continue
            score = 2
        if rule.city:
            if address.city.strip().lower() != rule.city.strip().lower():
                continue
            score = 3
        if rule.postal_prefix:
            if not (address.postal_code or "").replace(" ", "").upper().startswith(rule.postal_prefix.replace(" ", "").upper()):
                continue
            score = 10 + len(rule.postal_prefix)
        if best is None or (score, z.code) > (best[0], best[1]):
            best = (score, z.code, z)
    return best[2] if best else None


# ================================================================ rate cards
def rate_card_dict(c: RateCard) -> dict[str, Any]:
    return {"id": str(c.id), "name": c.name, "service_type": c.service_type,
            "customer_id": str(c.customer_id) if c.customer_id else None,
            "zone_id": str(c.zone_id) if c.zone_id else None, "currency": c.currency,
            "base_fee_minor": c.base_fee_minor, "included_weight_g": c.included_weight_g,
            "weight_step_g": c.weight_step_g, "per_step_minor": c.per_step_minor,
            "per_parcel_minor": c.per_parcel_minor, "per_km_minor": c.per_km_minor,
            "volumetric_divisor": c.volumetric_divisor, "min_charge_minor": c.min_charge_minor,
            "fragile_surcharge_minor": c.fragile_surcharge_minor, "insurance_bps": c.insurance_bps,
            "tax_rate_id": str(c.tax_rate_id) if c.tax_rate_id else None, "active": c.active, "version": c.version,
            "created_at": iso(c.created_at)}


def list_rate_cards(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    rows = ctx.db.scalars(repo.select(RateCard).order_by(RateCard.service_type, RateCard.name)).all()
    return {"items": [rate_card_dict(c) for c in rows]}


def create_rate_card(ctx: Ctx) -> Result:
    req = ctx.body(RateCardIn)
    repo = _repo(ctx)
    if req.customer_id:
        repo.require(Customer, req.customer_id, "customer")
    if req.zone_id:
        repo.require(PricingZone, req.zone_id, "pricing_zone")
    if req.tax_rate_id:
        repo.require(TaxRate, req.tax_rate_id, "tax_rate")
    card = repo.add(RateCard(id=uuid.uuid4(), **req.model_dump()))
    ctx.db.flush()
    ctx.audit("rate_card.created", target_type="rate_card", target_id=card.id)
    return Result(rate_card_dict(card), 201)


def update_rate_card(ctx: Ctx) -> dict[str, Any]:
    """Only name/active may change; prices are changed by creating a new card (history stays exact)."""
    req = ctx.body(RateCardUpdate)
    repo = _repo(ctx)
    card = repo.require(RateCard, ctx.path_uuid("rate_card_id"), "rate_card", lock=True)
    if card.version != req.version:
        raise ApiError(409, "stale_version", "This rate card was changed by someone else. Reload and try again.")
    for key in ("name", "active"):
        value = getattr(req, key)
        if value is not None:
            setattr(card, key, value)
    card.version += 1
    ctx.audit("rate_card.updated", target_type="rate_card", target_id=card.id)
    return rate_card_dict(card)


def select_rate_card(repo: TenantRepository, shipment: Shipment, z: Optional[PricingZone]) -> Optional[RateCard]:
    best = None
    for card in repo.db.scalars(repo.select(RateCard, RateCard.service_type == shipment.service_type,
                                            RateCard.active.is_(True))):
        if card.customer_id is not None and card.customer_id != shipment.customer_id:
            continue
        if card.zone_id is not None and (z is None or card.zone_id != z.id):
            continue
        key = (2 if card.customer_id else 0) + (1 if card.zone_id else 0)
        rank = (key, card.created_at or utcnow(), str(card.id))
        if best is None or rank > best[0]:
            best = (rank, card)
    return best[1] if best else None


# ================================================================== pricing
def _quote(ctx: Ctx, repo: TenantRepository, shipment: Shipment) -> dict[str, Any]:
    if shipment.status in UNPRICEABLE:
        raise ApiError(409, "not_priceable", f"A {shipment.status} shipment cannot be priced")
    z = match_zone(repo, shipment.recipient)
    card = select_rate_card(repo, shipment, z)
    if card is None:
        raise ApiError(422, "no_rate_card", f"No active rate card matches service '{shipment.service_type}'"
                                            + (f" in zone {z.code}" if z else ""))
    customer = repo.get(Customer, shipment.customer_id) if shipment.customer_id else None
    if customer is not None and customer.currency != card.currency:
        raise ApiError(409, "currency_mismatch", f"The rate card is in {card.currency} but the customer is billed in "
                                                 f"{customer.currency}; no exchange-rate source is configured")
    parcels = ctx.db.scalars(repo.select(ShipmentParcel, ShipmentParcel.shipment_id == shipment.id)).all()
    distance = None
    if card.per_km_minor is not None and shipment.sender.latitude is not None and shipment.recipient.latitude is not None:
        pts = [Point(float(shipment.sender.latitude), float(shipment.sender.longitude)),
               Point(float(shipment.recipient.latitude), float(shipment.recipient.longitude))]
        distance = HaversineEstimator().matrix(pts)[0][1]
    snapshot = {k: v for k, v in rate_card_dict(card).items() if k not in ("active", "created_at")}
    inputs = RateCardInput(**{k: getattr(card, k) for k in RateCardInput.__dataclass_fields__})
    try:
        q = price(inputs, [ParcelInput(p.weight_g, p.length_mm, p.width_mm, p.height_mm, p.fragile) for p in parcels],
                  declared_value_minor=shipment.declared_value_minor, distance_m=distance)
    except PricingError as exc:
        raise ApiError(422, exc.code, str(exc)) from None
    tax_code, breakdown = None, []
    if card.tax_rate_id:
        rate = repo.get(TaxRate, card.tax_rate_id)
        if rate is not None:
            comps = repo.db.scalars(repo.select(TaxRateComponent, TaxRateComponent.tax_rate_id == rate.id)
                                    .order_by(TaxRateComponent.sequence)).all()
            tax_code = rate.code
            breakdown = taxes(q.subtotal_minor, [TaxComponent(c.name, c.rate_bps) for c in comps])
            snapshot["tax_rate"] = {"code": rate.code, "name": rate.name,
                                    "components": [{"name": c.name, "rate_bps": c.rate_bps} for c in comps]}
    tax_total = sum(t["tax_minor"] for t in breakdown)
    return {"rate_card": card, "snapshot": snapshot, "zone": z, "weights": q.weights, "lines": q.lines,
            "subtotal_minor": q.subtotal_minor, "tax_breakdown": breakdown, "tax_minor": tax_total,
            "total_minor": q.subtotal_minor + tax_total, "tax_rate_code": tax_code, "distance_m": q.distance_m,
            "currency": card.currency}


def _quote_dict(q: dict[str, Any]) -> dict[str, Any]:
    w = q["weights"]
    return {"currency": q["currency"], "rate_card": {"id": str(q["rate_card"].id), "name": q["rate_card"].name},
            "zone": q["zone"].code if q["zone"] else None, "actual_weight_g": w.actual_g,
            "volumetric_weight_g": w.volumetric_g, "chargeable_weight_g": w.chargeable_g,
            "volumetric_divisor": q["rate_card"].volumetric_divisor, "distance_m": q["distance_m"],
            "lines": q["lines"], "subtotal_minor": q["subtotal_minor"], "tax_breakdown": q["tax_breakdown"],
            "tax_minor": q["tax_minor"], "total_minor": q["total_minor"]}


def charge_dict(c: ShipmentCharge) -> dict[str, Any]:
    return {"id": str(c.id), "shipment_id": str(c.shipment_id), "status": c.status, "currency": c.currency,
            "service_type": c.service_type, "zone_code": c.zone_code, "actual_weight_g": c.actual_weight_g,
            "volumetric_weight_g": c.volumetric_weight_g, "chargeable_weight_g": c.chargeable_weight_g,
            "distance_m": c.distance_m, "lines": c.lines, "subtotal_minor": c.subtotal_minor,
            "tax_minor": c.tax_minor, "total_minor": c.total_minor, "tax_rate_code": c.tax_rate_code,
            "tax_breakdown": c.tax_breakdown, "rate_card_snapshot": c.rate_card_snapshot,
            "priced_at": iso(c.priced_at), "invoice_id": str(c.invoice_id) if c.invoice_id else None,
            "voided_at": iso(c.voided_at), "void_reason": c.void_reason}


def price_shipment(ctx: Ctx, repo: TenantRepository, shipment: Shipment, *, replace: bool) -> ShipmentCharge:
    live = ctx.db.scalar(repo.select(ShipmentCharge, ShipmentCharge.shipment_id == shipment.id,
                                     ShipmentCharge.status.in_(("active", "invoiced"))).with_for_update())
    if live is not None:
        if live.status == "invoiced":
            raise ApiError(409, "charge_invoiced", "This shipment is already invoiced; use a credit note to adjust")
        if not replace:
            return live
    q = _quote(ctx, repo, shipment)
    if live is not None:
        live.status, live.voided_at, live.void_reason = "void", utcnow(), "Re-priced"
        ctx.db.flush()
    w = q["weights"]
    charge = repo.add(ShipmentCharge(
        shipment_id=shipment.id, customer_id=shipment.customer_id, status="active", rate_card_id=q["rate_card"].id,
        rate_card_snapshot=q["snapshot"], currency=q["currency"], service_type=shipment.service_type,
        zone_code=q["zone"].code if q["zone"] else None, actual_weight_g=w.actual_g,
        volumetric_weight_g=w.volumetric_g, chargeable_weight_g=w.chargeable_g, distance_m=q["distance_m"],
        lines=q["lines"], subtotal_minor=q["subtotal_minor"], tax_minor=q["tax_minor"],
        total_minor=q["total_minor"], tax_rate_code=q["tax_rate_code"], tax_breakdown=q["tax_breakdown"],
        priced_at=utcnow(), priced_by_user_id=ctx.user_id))
    ctx.db.flush()
    ctx.audit("shipment.priced", target_type="shipment", target_id=shipment.id, total_minor=charge.total_minor,
              currency=charge.currency)
    return charge


def auto_price(ctx: Ctx, repo: TenantRepository, shipment: Shipment) -> None:
    """Best-effort snapshot when a shipment is confirmed; no matching card simply leaves it unpriced."""
    try:
        with ctx.db.begin_nested():
            price_shipment(ctx, repo, shipment, replace=False)
    except ApiError:
        pass


def quote(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(QuoteRequest)
    repo = _repo(ctx)
    return _quote_dict(_quote(ctx, repo, repo.require(Shipment, req.shipment_id, "shipment")))


def create_charge(ctx: Ctx) -> Result:
    repo = _repo(ctx)
    shipment = repo.require(Shipment, ctx.path_uuid("shipment_id"), "shipment", lock=True)
    return Result(charge_dict(price_shipment(ctx, repo, shipment, replace=True)), 201)


def list_charges(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    shipment = repo.require(Shipment, ctx.path_uuid("shipment_id"), "shipment")
    rows = ctx.db.scalars(repo.select(ShipmentCharge, ShipmentCharge.shipment_id == shipment.id)
                          .order_by(ShipmentCharge.priced_at.desc())).all()
    return {"items": [charge_dict(c) for c in rows]}


def uninvoiced(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    stmt = repo.select(ShipmentCharge, ShipmentCharge.status == "active", ShipmentCharge.customer_id.is_not(None))
    if ctx.query.get("customer_id"):
        try:
            stmt = stmt.where(ShipmentCharge.customer_id == uuid.UUID(ctx.query["customer_id"]))
        except ValueError:
            raise ApiError(422, "validation_error", "customer_id must be a UUID") from None
    rows = ctx.db.scalars(stmt.order_by(ShipmentCharge.priced_at)).all()
    tracking = {s.id: s.tracking_number for s in repo.get_many(Shipment, {c.shipment_id for c in rows})}
    return {"items": [{**charge_dict(c), "tracking_number": tracking.get(c.shipment_id)} for c in rows]}


# ================================================================= invoices
def _next_number(ctx: Ctx, series: str, year: int) -> str:
    """Gap-free numbering: create the (org, series, year) row race-free, then increment it under a row lock."""
    if ctx.db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    ctx.db.execute(insert(DocumentSequence).values(organization_id=ctx.org_id, series=series, year=year,
                                                   next_number=1).on_conflict_do_nothing())
    row = ctx.db.scalar(select(DocumentSequence).where(
        DocumentSequence.organization_id == ctx.org_id, DocumentSequence.series == series,
        DocumentSequence.year == year).with_for_update())
    assert row is not None
    number = row.next_number
    row.next_number += 1
    return f"{series}-{year}-{number:05d}"


def recompute(inv: Invoice) -> None:
    inv.balance_minor = inv.total_minor - inv.amount_paid_minor - inv.amount_credited_minor
    if inv.balance_minor < 0:
        raise ApiError(409, "over_allocation", "This would take the invoice balance below zero")
    if inv.status in ("issued", "partially_paid", "paid"):
        inv.status = "paid" if inv.balance_minor == 0 else (
            "partially_paid" if inv.amount_paid_minor + inv.amount_credited_minor > 0 else "issued")
    inv.version += 1


def _overdue(inv: Invoice, on: date) -> bool:
    return inv.status in OPEN_INVOICE and inv.due_date is not None and inv.due_date < on and inv.balance_minor > 0


def invoice_summary(inv: Invoice, customer_name: Optional[str], on: date) -> dict[str, Any]:
    return {"id": str(inv.id), "number": inv.number, "status": inv.status, "customer_id": str(inv.customer_id),
            "customer_name": customer_name, "currency": inv.currency, "issue_date": inv.issue_date.isoformat()
            if inv.issue_date else None, "due_date": inv.due_date.isoformat() if inv.due_date else None,
            "subtotal_minor": inv.subtotal_minor, "tax_minor": inv.tax_minor, "total_minor": inv.total_minor,
            "amount_paid_minor": inv.amount_paid_minor, "amount_credited_minor": inv.amount_credited_minor,
            "balance_minor": inv.balance_minor, "overdue": _overdue(inv, on), "created_at": iso(inv.created_at)}


def invoice_detail(ctx: Ctx, repo: TenantRepository, inv: Invoice, *, for_customer: bool = False) -> dict[str, Any]:
    customer = repo.get(Customer, inv.customer_id)
    lines = ctx.db.scalars(repo.select(InvoiceLine, InvoiceLine.invoice_id == inv.id).order_by(InvoiceLine.sequence)).all()
    line_taxes = ctx.db.scalars(repo.select(InvoiceLineTax, InvoiceLineTax.invoice_id == inv.id)).all()
    by_line: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for t in line_taxes:
        by_line.setdefault(t.invoice_line_id, []).append({"name": t.name, "rate_bps": t.rate_bps,
                                                          "taxable_minor": t.taxable_minor, "tax_minor": t.tax_minor})
    tax_summary: dict[tuple[str, int], int] = {}
    for t in line_taxes:
        tax_summary[(t.name, t.rate_bps)] = tax_summary.get((t.name, t.rate_bps), 0) + t.tax_minor
    credits = ctx.db.scalars(repo.select(CreditNote, CreditNote.invoice_id == inv.id).order_by(CreditNote.issued_at)).all()
    allocs = ctx.db.execute(select(PaymentAllocation, Payment).join(
        Payment, (Payment.id == PaymentAllocation.payment_id) & (Payment.organization_id == PaymentAllocation.organization_id))
        .where(PaymentAllocation.organization_id == ctx.org_id, PaymentAllocation.invoice_id == inv.id)
        .order_by(PaymentAllocation.created_at)).all()
    tracking = {s.id: s.tracking_number for s in repo.get_many(Shipment, {ln.shipment_id for ln in lines if ln.shipment_id})}
    out = {**invoice_summary(inv, customer.name if customer else None, today(ctx)),
           "notes": inv.notes, "billing_snapshot": inv.billing_snapshot, "issued_at": iso(inv.issued_at),
           "voided_at": iso(inv.voided_at), "void_reason": inv.void_reason, "version": inv.version,
           "lines": [{"sequence": ln.sequence, "description": ln.description, "quantity": ln.quantity,
                      "unit_amount_minor": ln.unit_amount_minor, "amount_minor": ln.amount_minor,
                      "tax_minor": ln.tax_minor, "total_minor": ln.total_minor, "tax_rate_code": ln.tax_rate_code,
                      "service_type": ln.service_type,
                      "tracking_number": tracking.get(ln.shipment_id) if ln.shipment_id else None,
                      "taxes": by_line.get(ln.id, [])} for ln in lines],
           "tax_summary": [{"name": n, "rate_bps": r, "tax_minor": a} for (n, r), a in sorted(tax_summary.items())],
           "credit_notes": [{"id": str(c.id), "number": c.number, "total_minor": c.total_minor,
                             "tax_minor": c.tax_minor, "reason": c.reason, "issue_date": c.issue_date.isoformat()}
                            for c in credits],
           "payments": [{"payment_id": str(p.id), "amount_minor": a.amount_minor, "status": a.status,
                         "method": p.method, "reference": p.reference, "received_on": p.received_on.isoformat()}
                        for a, p in allocs]}
    if for_customer:
        out.pop("notes", None)
    return out


def list_invoices(ctx: Ctx) -> dict[str, Any]:
    limit, offset = page_params(ctx)
    repo = _repo(ctx)
    stmt = repo.select(Invoice)
    q = ctx.query
    if q.get("status"):
        stmt = stmt.where(Invoice.status.in_(q["status"].split(",")))
    if q.get("customer_id"):
        try:
            stmt = stmt.where(Invoice.customer_id == uuid.UUID(q["customer_id"]))
        except ValueError:
            raise ApiError(422, "validation_error", "customer_id must be a UUID") from None
    if q.get("overdue") == "true":
        stmt = stmt.where(Invoice.status.in_(OPEN_INVOICE), Invoice.due_date < today(ctx), Invoice.balance_minor > 0)
    total = repo.count(stmt)
    rows = ctx.db.scalars(stmt.order_by(Invoice.created_at.desc(), Invoice.id).limit(limit).offset(offset)).all()
    names = {c.id: c.name for c in repo.get_many(Customer, {i.customer_id for i in rows})}
    on = today(ctx)
    return paged([invoice_summary(i, names.get(i.customer_id), on) for i in rows], total, limit, offset)


def get_invoice(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    return invoice_detail(ctx, repo, repo.require(Invoice, ctx.path_uuid("invoice_id"), "invoice"))


def create_invoice(ctx: Ctx) -> Result:
    req = ctx.body(InvoiceCreate)
    repo = _repo(ctx)
    customer = repo.require(Customer, req.customer_id, "customer")
    stmt = repo.select(ShipmentCharge, ShipmentCharge.customer_id == customer.id, ShipmentCharge.status == "active")
    if req.charge_ids is not None:
        stmt = stmt.where(ShipmentCharge.id.in_(req.charge_ids))
    charges = list(ctx.db.scalars(stmt.order_by(ShipmentCharge.priced_at, ShipmentCharge.id).with_for_update()))
    if req.charge_ids is not None and len(charges) != len(set(req.charge_ids)):
        raise ApiError(409, "charge_unavailable", "Some charges do not exist, belong to another customer or are "
                                                  "already invoiced")
    if not charges:
        raise ApiError(409, "nothing_to_invoice", "This customer has no uninvoiced charges")
    wrong = sorted({c.currency for c in charges if c.currency != customer.currency})
    if wrong:
        raise ApiError(409, "currency_mismatch", f"Charges in {', '.join(wrong)} cannot be invoiced to a "
                                                 f"{customer.currency} customer; no currency conversion is configured")
    inv = repo.add(Invoice(id=uuid.uuid4(), customer_id=customer.id, status="draft", currency=customer.currency,
                           notes=req.notes, created_by_user_id=ctx.user_id))
    ctx.db.flush()
    tracking = {s.id: s for s in repo.get_many(Shipment, {c.shipment_id for c in charges})}
    subtotal = tax = 0
    for seq, c in enumerate(charges, start=1):
        s = tracking.get(c.shipment_id)
        desc = (f"Shipment {s.tracking_number if s else c.shipment_id} - {c.service_type.replace('_', ' ')}, "
                f"{c.chargeable_weight_g / 1000:g} kg chargeable")
        line = repo.add(InvoiceLine(id=uuid.uuid4(), invoice_id=inv.id, sequence=seq, shipment_charge_id=c.id,
                                    shipment_id=c.shipment_id, service_type=c.service_type, description=desc[:300],
                                    quantity=1, unit_amount_minor=c.subtotal_minor, amount_minor=c.subtotal_minor,
                                    tax_minor=c.tax_minor, total_minor=c.total_minor, tax_rate_code=c.tax_rate_code))
        ctx.db.flush()
        for t in c.tax_breakdown:
            repo.add(InvoiceLineTax(invoice_line_id=line.id, invoice_id=inv.id, name=t["name"], rate_bps=t["rate_bps"],
                                    taxable_minor=t["taxable_minor"], tax_minor=t["tax_minor"]))
        subtotal += c.subtotal_minor
        tax += c.tax_minor
        c.status, c.invoice_id = "invoiced", inv.id
    inv.subtotal_minor, inv.tax_minor, inv.total_minor = subtotal, tax, subtotal + tax
    inv.balance_minor = inv.total_minor
    ctx.db.flush()
    ctx.audit("invoice.draft_created", target_type="invoice", target_id=inv.id, lines=len(charges))
    return Result(invoice_detail(ctx, repo, inv), 201)


def delete_draft(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    inv = repo.require(Invoice, ctx.path_uuid("invoice_id"), "invoice", lock=True)
    if inv.status != "draft":
        raise ApiError(409, "invoice_issued", "Only draft invoices can be deleted; void or credit an issued invoice")
    for c in ctx.db.scalars(repo.select(ShipmentCharge, ShipmentCharge.invoice_id == inv.id)):
        c.status, c.invoice_id = "active", None
    for t in ctx.db.scalars(repo.select(InvoiceLineTax, InvoiceLineTax.invoice_id == inv.id)):
        ctx.db.delete(t)
    ctx.db.flush()
    for ln in ctx.db.scalars(repo.select(InvoiceLine, InvoiceLine.invoice_id == inv.id)):
        ctx.db.delete(ln)
    ctx.db.flush()
    ctx.db.delete(inv)
    ctx.audit("invoice.draft_deleted", target_type="invoice", target_id=inv.id)
    return {"ok": True}


def issue_invoice(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(InvoiceIssue) if ctx.raw_body else InvoiceIssue()
    repo = _repo(ctx)
    inv = repo.require(Invoice, ctx.path_uuid("invoice_id"), "invoice", lock=True)
    if inv.status != "draft":
        raise ApiError(409, "invoice_issued", f"Invoice {inv.number} is already {inv.status}")
    if inv.total_minor <= 0:
        raise ApiError(409, "empty_invoice", "An invoice must have a positive total to be issued")
    customer = repo.require(Customer, inv.customer_id, "customer")
    issue_on = req.issue_date or today(ctx)
    inv.number = _next_number(ctx, "INV", issue_on.year)
    inv.issue_date = issue_on
    inv.due_date = req.due_date or issue_on + timedelta(days=customer.payment_terms_days)
    org = ctx.organization
    inv.billing_snapshot = {
        "seller": {"name": org.name if org else None, "country_code": org.country_code if org else None,
                   "tax_id": (org.settings or {}).get("tax_id") if org else None},
        "customer": {"name": customer.name, "customer_code": customer.customer_code, "tax_id": customer.tax_id,
                     "email": customer.email, "line1": customer.billing_line1, "line2": customer.billing_line2,
                     "city": customer.billing_city, "region": customer.billing_region,
                     "postal_code": customer.billing_postal_code, "country_code": customer.billing_country_code}}
    inv.status, inv.issued_at, inv.issued_by_user_id = "issued", utcnow(), ctx.user_id
    recompute(inv)
    ctx.audit("invoice.issued", target_type="invoice", target_id=inv.id, number=inv.number, total_minor=inv.total_minor)
    return invoice_detail(ctx, repo, inv)


def void_invoice(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(VoidRequest)
    repo = _repo(ctx)
    inv = repo.require(Invoice, ctx.path_uuid("invoice_id"), "invoice", lock=True)
    if inv.status != "issued" or inv.amount_paid_minor or inv.amount_credited_minor:
        raise ApiError(409, "cannot_void", "Only issued invoices without payments or credit notes can be voided")
    inv.status, inv.voided_at, inv.void_reason = "void", utcnow(), req.reason
    inv.version += 1
    for c in ctx.db.scalars(repo.select(ShipmentCharge, ShipmentCharge.invoice_id == inv.id)):
        c.status, c.invoice_id = "active", None   # charges can be invoiced again
    ctx.audit("invoice.voided", target_type="invoice", target_id=inv.id, number=inv.number, reason=req.reason)
    return invoice_detail(ctx, repo, inv)


def create_credit_note(ctx: Ctx) -> Result:
    req = ctx.body(CreditNoteCreate)
    repo = _repo(ctx)
    inv = repo.require(Invoice, ctx.path_uuid("invoice_id"), "invoice", lock=True)
    if inv.status not in OPEN_INVOICE:
        raise ApiError(409, "not_creditable", "Credit notes apply to issued invoices with an outstanding balance")
    amount = inv.balance_minor if req.full_balance else req.amount_minor
    assert amount is not None
    if amount > inv.balance_minor:
        raise ApiError(409, "over_credit", f"The credit exceeds the outstanding balance "
                                           f"({money(inv.balance_minor, inv.currency)})")
    sub, tax = allocate_tax_share(amount, inv.total_minor, inv.tax_minor)
    on = today(ctx)
    note = repo.add(CreditNote(id=uuid.uuid4(), invoice_id=inv.id, customer_id=inv.customer_id,
                               number=_next_number(ctx, "CN", on.year), currency=inv.currency, subtotal_minor=sub,
                               tax_minor=tax, total_minor=amount, reason=req.reason, issue_date=on, issued_at=utcnow(),
                               issued_by_user_id=ctx.user_id))
    inv.amount_credited_minor += amount
    recompute(inv)
    ctx.db.flush()
    ctx.audit("credit_note.issued", target_type="invoice", target_id=inv.id, number=note.number, total_minor=amount)
    return Result({"credit_note": {"id": str(note.id), "number": note.number, "total_minor": amount,
                                   "subtotal_minor": sub, "tax_minor": tax},
                   "invoice": invoice_detail(ctx, repo, inv)}, 201)


# ================================================================= payments
def _applied(ctx: Ctx, payment: Payment) -> tuple[int, int]:
    allocated = ctx.db.scalar(select(func.coalesce(func.sum(PaymentAllocation.amount_minor), 0)).where(
        PaymentAllocation.organization_id == payment.organization_id, PaymentAllocation.payment_id == payment.id,
        PaymentAllocation.status == "active")) or 0
    refunded = ctx.db.scalar(select(func.coalesce(func.sum(Refund.amount_minor), 0)).where(
        Refund.organization_id == payment.organization_id, Refund.payment_id == payment.id)) or 0
    return int(allocated), int(refunded)


def payment_dict(ctx: Ctx, repo: TenantRepository, p: Payment, *, detail: bool = False) -> dict[str, Any]:
    allocated, refunded = _applied(ctx, p)
    out = {"id": str(p.id), "customer_id": str(p.customer_id), "method": p.method, "reference": p.reference,
           "received_on": p.received_on.isoformat(), "amount_minor": p.amount_minor, "currency": p.currency,
           "status": p.status, "source": p.source, "allocated_minor": allocated, "refunded_minor": refunded,
           "unapplied_minor": p.amount_minor - allocated - refunded if p.status == "recorded" else 0,
           "notes": p.notes, "recorded_at": iso(p.recorded_at), "voided_at": iso(p.voided_at),
           "void_reason": p.void_reason}
    if detail:
        rows = ctx.db.execute(select(PaymentAllocation, Invoice.number).join(
            Invoice, (Invoice.id == PaymentAllocation.invoice_id) & (Invoice.organization_id == PaymentAllocation.organization_id))
            .where(PaymentAllocation.organization_id == ctx.org_id, PaymentAllocation.payment_id == p.id)
            .order_by(PaymentAllocation.created_at)).all()
        out["allocations"] = [{"invoice_id": str(a.invoice_id), "invoice_number": num, "amount_minor": a.amount_minor,
                               "status": a.status, "created_at": iso(a.created_at)} for a, num in rows]
        out["refunds"] = [{"id": str(r.id), "amount_minor": r.amount_minor, "refunded_on": r.refunded_on.isoformat(),
                           "method": r.method, "reference": r.reference, "reason": r.reason}
                          for r in ctx.db.scalars(repo.select(Refund, Refund.payment_id == p.id))]
    return out


def _allocate(ctx: Ctx, repo: TenantRepository, payment: Payment, allocations: list[AllocationIn], available: int) -> None:
    if not allocations:
        return
    if sum(a.amount_minor for a in allocations) > available:
        raise ApiError(409, "over_allocation", "Allocations exceed the payment's unapplied amount")
    ids = [a.invoice_id for a in allocations]
    if len(set(ids)) != len(ids):
        raise ApiError(422, "duplicate_invoice", "Allocate to each invoice at most once per request")
    invoices = {i.id: i for i in repo.get_many(Invoice, ids, lock=True)}
    for a in allocations:
        inv = invoices.get(a.invoice_id)
        if inv is None or inv.customer_id != payment.customer_id:
            raise ApiError(404, "invoice_not_found", "Invoice not found for this customer")
        if inv.status not in OPEN_INVOICE:
            raise ApiError(409, "invoice_not_open", f"Invoice {inv.number or 'draft'} is {inv.status}")
        if inv.currency != payment.currency:
            raise ApiError(409, "currency_mismatch", "Payment and invoice currencies differ; no conversion is configured")
        if a.amount_minor > inv.balance_minor:
            raise ApiError(409, "over_allocation", f"Allocation exceeds the balance of {inv.number} "
                                                   f"({money(inv.balance_minor, inv.currency)})")
        repo.add(PaymentAllocation(payment_id=payment.id, invoice_id=inv.id, amount_minor=a.amount_minor,
                                   status="active", created_at=utcnow(), created_by_user_id=ctx.user_id))
        inv.amount_paid_minor += a.amount_minor
        recompute(inv)


def create_payment(ctx: Ctx) -> Result:
    req = ctx.body(PaymentCreate)
    repo = _repo(ctx)

    def effect() -> Result:
        customer = repo.require(Customer, req.customer_id, "customer")
        if req.currency != customer.currency:
            raise ApiError(409, "currency_mismatch", f"{customer.name} is billed in {customer.currency}")
        if req.received_on > today(ctx) + timedelta(days=1):
            raise ApiError(422, "future_payment", "A payment cannot be recorded with a future receipt date")
        payment = repo.add(Payment(id=uuid.uuid4(), customer_id=customer.id, method=req.method, reference=req.reference,
                                   received_on=req.received_on, amount_minor=req.amount_minor, currency=req.currency,
                                   status="recorded", source="manual", notes=req.notes,
                                   recorded_by_user_id=ctx.user_id, recorded_at=utcnow()))
        ctx.db.flush()
        _allocate(ctx, repo, payment, req.allocations, payment.amount_minor)
        ctx.db.flush()
        ctx.audit("payment.recorded", target_type="payment", target_id=payment.id, amount_minor=payment.amount_minor,
                  currency=payment.currency, method=payment.method, allocations=len(req.allocations))
        return Result(payment_dict(ctx, repo, payment, detail=True), 201)

    return run_idempotent(ctx, f"payment.create:{ctx.org_id}", header_key(ctx), ctx.raw_body, effect)


def allocate_payment(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(AllocationRequest)
    repo = _repo(ctx)
    payment = repo.require(Payment, ctx.path_uuid("payment_id"), "payment", lock=True)
    if payment.status != "recorded":
        raise ApiError(409, "payment_void", "A voided payment cannot be allocated")
    allocated, refunded = _applied(ctx, payment)
    _allocate(ctx, repo, payment, req.allocations, payment.amount_minor - allocated - refunded)
    ctx.db.flush()
    ctx.audit("payment.allocated", target_type="payment", target_id=payment.id, allocations=len(req.allocations))
    return payment_dict(ctx, repo, payment, detail=True)


def void_payment(ctx: Ctx) -> dict[str, Any]:
    req = ctx.body(VoidRequest)
    repo = _repo(ctx)
    payment = repo.require(Payment, ctx.path_uuid("payment_id"), "payment", lock=True)
    if payment.status != "recorded":
        raise ApiError(409, "payment_void", "This payment is already void")
    if _applied(ctx, payment)[1]:
        raise ApiError(409, "payment_refunded", "A payment with refunds cannot be voided")
    allocations = list(ctx.db.scalars(repo.select(PaymentAllocation, PaymentAllocation.payment_id == payment.id,
                                                  PaymentAllocation.status == "active").with_for_update()))
    invoices = {i.id: i for i in repo.get_many(Invoice, [a.invoice_id for a in allocations], lock=True)}
    now = utcnow()
    for a in allocations:
        a.status, a.reversed_at = "reversed", now
        inv = invoices[a.invoice_id]
        inv.amount_paid_minor -= a.amount_minor
        recompute(inv)
    payment.status, payment.voided_at, payment.voided_by_user_id, payment.void_reason = "void", now, ctx.user_id, req.reason
    ctx.audit("payment.voided", target_type="payment", target_id=payment.id, reason=req.reason)
    ctx.db.flush()
    return payment_dict(ctx, repo, payment, detail=True)


def refund_payment(ctx: Ctx) -> Result:
    req = ctx.body(RefundCreate)
    repo = _repo(ctx)
    payment = repo.require(Payment, ctx.path_uuid("payment_id"), "payment", lock=True)
    if payment.status != "recorded":
        raise ApiError(409, "payment_void", "A voided payment cannot be refunded")
    allocated, refunded = _applied(ctx, payment)
    if req.amount_minor > payment.amount_minor - allocated - refunded:
        raise ApiError(409, "over_refund", "Only the unapplied part of a payment can be refunded")
    repo.add(Refund(payment_id=payment.id, amount_minor=req.amount_minor, currency=payment.currency,
                    refunded_on=req.refunded_on, method=req.method, reference=req.reference, reason=req.reason,
                    recorded_by_user_id=ctx.user_id, recorded_at=utcnow()))
    ctx.db.flush()
    ctx.audit("payment.refunded", target_type="payment", target_id=payment.id, amount_minor=req.amount_minor)
    return Result(payment_dict(ctx, repo, payment, detail=True), 201)


def list_payments(ctx: Ctx) -> dict[str, Any]:
    limit, offset = page_params(ctx)
    repo = _repo(ctx)
    stmt = repo.select(Payment)
    if ctx.query.get("customer_id"):
        try:
            stmt = stmt.where(Payment.customer_id == uuid.UUID(ctx.query["customer_id"]))
        except ValueError:
            raise ApiError(422, "validation_error", "customer_id must be a UUID") from None
    if ctx.query.get("unapplied") == "true":
        stmt = stmt.where(Payment.status == "recorded")
    total = repo.count(stmt)
    rows = ctx.db.scalars(stmt.order_by(Payment.received_on.desc(), Payment.recorded_at.desc())
                          .limit(limit).offset(offset)).all()
    names = {c.id: c.name for c in repo.get_many(Customer, {p.customer_id for p in rows})}
    items = [{**payment_dict(ctx, repo, p), "customer_name": names.get(p.customer_id)} for p in rows]
    if ctx.query.get("unapplied") == "true":
        items = [i for i in items if i["unapplied_minor"] > 0]
    return paged(items, total, limit, offset)


def get_payment(ctx: Ctx) -> dict[str, Any]:
    repo = _repo(ctx)
    return payment_dict(ctx, repo, repo.require(Payment, ctx.path_uuid("payment_id"), "payment"), detail=True)


# ====================================================================== PDF
def invoice_pdf_bytes(detail: dict[str, Any]) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    cur = detail["currency"]
    styles = getSampleStyleSheet()
    snap = detail.get("billing_snapshot") or {}
    seller, buyer = snap.get("seller", {}), snap.get("customer", {})
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm,
                            bottomMargin=18 * mm, title=f"Invoice {detail['number'] or 'DRAFT'}")
    p = lambda text, style="Normal": Paragraph(escape(str(text or "")), styles[style])  # noqa: E731
    story = [p(f"{seller.get('name') or ''}", "Title"),
             p(f"Invoice {detail['number'] or 'DRAFT'}  ·  Status: {detail['status'].replace('_', ' ')}", "Heading2"),
             p(f"Issue date: {detail['issue_date'] or '-'}    Due date: {detail['due_date'] or '-'}"),
             Spacer(1, 4 * mm), p("Bill to", "Heading4"), p(buyer.get("name") or detail.get("customer_name")),
             p(", ".join(x for x in (buyer.get("line1"), buyer.get("city"), buyer.get("postal_code"),
                                     buyer.get("country_code")) if x)),
             p(f"Tax ID: {buyer.get('tax_id')}") if buyer.get("tax_id") else Spacer(1, 1), Spacer(1, 5 * mm)]
    rows = [["#", "Description", "Amount", "Tax", "Total"]]
    for ln in detail["lines"]:
        rows.append([ln["sequence"], Paragraph(escape(ln["description"]), styles["Normal"]),
                     money(ln["amount_minor"], cur), money(ln["tax_minor"], cur), money(ln["total_minor"], cur)])
    table = Table(rows, colWidths=[10 * mm, 82 * mm, 26 * mm, 24 * mm, 28 * mm], repeatRows=1)
    table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
                               ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
                               ("GRID", (0, 0), (-1, -1), 0.25, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [table, Spacer(1, 4 * mm)]
    totals = [["Subtotal", money(detail["subtotal_minor"], cur)]]
    totals += [[f"{t['name']} ({t['rate_bps'] / 100:g}%)", money(t["tax_minor"], cur)] for t in detail["tax_summary"]]
    totals += [["Total", money(detail["total_minor"], cur)], ["Paid", money(detail["amount_paid_minor"], cur)],
               ["Credited", money(detail["amount_credited_minor"], cur)],
               ["Balance due", money(detail["balance_minor"], cur)]]
    tt = Table(totals, colWidths=[50 * mm, 34 * mm], hAlign="RIGHT")
    tt.setStyle(TableStyle([("ALIGN", (1, 0), (1, -1), "RIGHT"), ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                            ("LINEABOVE", (0, -1), (-1, -1), 0.5, colors.black)]))
    story += [tt, Spacer(1, 6 * mm),
              p("Tax amounts are calculated from the organization's configured tax rates; this document has not "
                "been reviewed for legal or tax compliance by the software provider.", "Italic")]
    doc.build(story)
    return buf.getvalue()


def invoice_pdf(ctx: Ctx) -> Result:
    repo = _repo(ctx)
    detail = invoice_detail(ctx, repo, repo.require(Invoice, ctx.path_uuid("invoice_id"), "invoice"))
    return Result("application/pdf", raw=invoice_pdf_bytes(detail),
                  headers={"Content-Disposition": f'attachment; filename="{detail["number"] or "draft-invoice"}.pdf"'})


# =================================================================== portal
def portal_billing_summary(ctx: Ctx, repo: TenantRepository, customer: Customer) -> dict[str, Any]:
    on = today(ctx)
    open_rows = ctx.db.scalars(repo.select(Invoice, Invoice.customer_id == customer.id,
                                           Invoice.status.in_(OPEN_INVOICE))).all()
    recent = ctx.db.scalars(repo.select(Invoice, Invoice.customer_id == customer.id, Invoice.status != "draft")
                            .order_by(Invoice.issue_date.desc(), Invoice.created_at.desc()).limit(5)).all()
    payments = ctx.db.scalars(repo.select(Payment, Payment.customer_id == customer.id, Payment.status == "recorded")
                              .order_by(Payment.received_on.desc()).limit(5)).all()
    return {"currency": customer.currency, "outstanding_invoices": len(open_rows),
            "outstanding_minor": sum(i.balance_minor for i in open_rows),
            "overdue_invoices": sum(1 for i in open_rows if _overdue(i, on)),
            "overdue_minor": sum(i.balance_minor for i in open_rows if _overdue(i, on)),
            "recent_invoices": [invoice_summary(i, customer.name, on) for i in recent],
            "recent_payments": [{"received_on": p.received_on.isoformat(), "amount_minor": p.amount_minor,
                                 "currency": p.currency, "method": p.method, "reference": p.reference}
                                for p in payments]}


def _portal_invoice(ctx: Ctx, repo: TenantRepository, customer: Customer) -> Invoice:
    inv = ctx.db.scalar(repo.select(Invoice, Invoice.id == ctx.path_uuid("invoice_id"),
                                    Invoice.customer_id == customer.id, Invoice.status != "draft"))
    if inv is None:
        raise ApiError(404, "invoice_not_found", "Invoice not found")
    return inv


@portal
def portal_invoices(ctx: Ctx, account, customer: Customer) -> dict[str, Any]:
    limit, offset = page_params(ctx)
    repo = _repo(ctx)
    stmt = repo.select(Invoice, Invoice.customer_id == customer.id, Invoice.status != "draft")
    if ctx.query.get("status"):
        stmt = stmt.where(Invoice.status.in_(ctx.query["status"].split(",")))
    total = repo.count(stmt)
    rows = ctx.db.scalars(stmt.order_by(Invoice.issue_date.desc(), Invoice.id).limit(limit).offset(offset)).all()
    on = today(ctx)
    return paged([invoice_summary(i, customer.name, on) for i in rows], total, limit, offset)


@portal
def portal_invoice(ctx: Ctx, account, customer: Customer) -> dict[str, Any]:
    repo = _repo(ctx)
    return invoice_detail(ctx, repo, _portal_invoice(ctx, repo, customer), for_customer=True)


@portal
def portal_invoice_pdf(ctx: Ctx, account, customer: Customer) -> Result:
    repo = _repo(ctx)
    detail = invoice_detail(ctx, repo, _portal_invoice(ctx, repo, customer), for_customer=True)
    return Result("application/pdf", raw=invoice_pdf_bytes(detail),
                  headers={"Content-Disposition": f'attachment; filename="{detail["number"]}.pdf"'})


@portal
def portal_payments(ctx: Ctx, account, customer: Customer) -> dict[str, Any]:
    limit, offset = page_params(ctx)
    repo = _repo(ctx)
    stmt = repo.select(Payment, Payment.customer_id == customer.id)
    total = repo.count(stmt)
    rows = ctx.db.scalars(stmt.order_by(Payment.received_on.desc()).limit(limit).offset(offset)).all()
    items = []
    for p in rows:
        d = payment_dict(ctx, repo, p, detail=True)
        items.append({k: d[k] for k in ("received_on", "amount_minor", "currency", "method", "reference", "status",
                                        "allocated_minor", "unapplied_minor", "refunded_minor", "allocations")})
    return paged(items, total, limit, offset)
