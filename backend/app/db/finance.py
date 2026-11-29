"""Finance persistence (Phase 09). Money is always integer minor units + ISO 4217 currency.

History preservation (PostgreSQL triggers, migration 20261128_0008):
* ``shipment_charges`` is a pricing SNAPSHOT: amounts and the rate card used are
  frozen; only status / invoice link / void fields may change.
* ``invoices`` are editable only while ``draft``; once issued only payment/credit
  balances, status and void fields may change, and they can never be deleted.
  ``invoice_lines`` / ``invoice_line_taxes`` cannot be inserted, changed or
  deleted once their invoice has left draft.
* ``credit_notes`` and ``refunds`` are immutable; ``payments`` and
  ``payment_allocations`` only change status (void / reversed), never amounts.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint,
                        Index, Integer, JSON, String, UniqueConstraint, Uuid, text)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, in_clause as _in, organization_fk

SERVICE_TYPES = ("standard", "express", "same_day", "economy")
CHARGE_STATUSES = ("active", "invoiced", "void")
INVOICE_STATUSES = ("draft", "issued", "partially_paid", "paid", "void")
PAYMENT_METHODS = ("bank_transfer", "upi", "cash", "cheque", "card_manual", "other")
PAYMENT_STATUSES = ("recorded", "void")
ALLOCATION_STATUSES = ("active", "reversed")
SERIES = ("INV", "CN")
MAX_MINOR = 10**13


def _fk(columns: list[str], table: str, name: str, ondelete: str = "RESTRICT") -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["organization_id", *columns], [f"{table}.organization_id", f"{table}.id"],
                                ondelete=ondelete, name=name)


def _currency(table: str) -> CheckConstraint:
    return CheckConstraint("length(currency) = 3 AND currency = upper(currency)", name=f"ck_{table}_currency")


def _user_fk() -> Mapped[uuid.UUID | None]:
    return mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))


class TaxRate(TimestampMixin, Base):
    __tablename__ = "tax_rates"
    __table_args__ = (UniqueConstraint("organization_id", "id", name="uq_tax_rates_org_id"),
                      UniqueConstraint("organization_id", "code", name="uq_tax_rates_org_code"))
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500))
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")


class TaxRateComponent(Base):
    """One named component (e.g. CGST 9%, SGST 9%). ``rate_bps`` = basis points (1800 = 18.00%)."""
    __tablename__ = "tax_rate_components"
    __table_args__ = (UniqueConstraint("tax_rate_id", "sequence", name="uq_tax_rate_components_sequence"),
                      CheckConstraint("rate_bps BETWEEN 0 AND 10000", name="ck_tax_rate_components_rate"),
                      _fk(["tax_rate_id"], "tax_rates", "fk_tax_rate_components_rate", "CASCADE"))
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    tax_rate_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    rate_bps: Mapped[int] = mapped_column(Integer, nullable=False)


class PricingZone(TimestampMixin, Base):
    __tablename__ = "pricing_zones"
    __table_args__ = (UniqueConstraint("organization_id", "id", name="uq_pricing_zones_org_id"),
                      UniqueConstraint("organization_id", "code", name="uq_pricing_zones_org_code"))
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)


class PricingZoneRule(Base):
    """Matches a DESTINATION address. Most specific rule wins: postal prefix > city > region > country."""
    __tablename__ = "pricing_zone_rules"
    __table_args__ = (CheckConstraint("length(country_code) = 2", name="ck_pricing_zone_rules_country"),
                      _fk(["zone_id"], "pricing_zones", "fk_pricing_zone_rules_zone", "CASCADE"),
                      Index("ix_pricing_zone_rules_org_country", "organization_id", "country_code"))
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    zone_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    country_code: Mapped[str] = mapped_column(String(2), nullable=False)
    region: Mapped[str | None] = mapped_column(String(100))
    city: Mapped[str | None] = mapped_column(String(100))
    postal_prefix: Mapped[str | None] = mapped_column(String(20))


class RateCard(TimestampMixin, Base):
    __tablename__ = "rate_cards"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_rate_cards_org_id"),
        CheckConstraint(_in("service_type", SERVICE_TYPES), name="ck_rate_cards_service"),
        _currency("rate_cards"),
        CheckConstraint("base_fee_minor >= 0 AND per_step_minor >= 0 AND per_parcel_minor >= 0 AND "
                        "min_charge_minor >= 0 AND fragile_surcharge_minor >= 0 AND "
                        "(per_km_minor IS NULL OR per_km_minor >= 0)", name="ck_rate_cards_amounts"),
        CheckConstraint("weight_step_g > 0 AND included_weight_g >= 0", name="ck_rate_cards_weights"),
        CheckConstraint("volumetric_divisor BETWEEN 1000 AND 10000", name="ck_rate_cards_divisor"),
        CheckConstraint("insurance_bps BETWEEN 0 AND 10000", name="ck_rate_cards_insurance"),
        _fk(["customer_id"], "customers", "fk_rate_cards_customer"),
        _fk(["zone_id"], "pricing_zones", "fk_rate_cards_zone"),
        _fk(["tax_rate_id"], "tax_rates", "fk_rate_cards_tax_rate"),
        Index("ix_rate_cards_lookup", "organization_id", "service_type", "active"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    service_type: Mapped[str] = mapped_column(String(16), nullable=False)
    zone_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    base_fee_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    included_weight_g: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    weight_step_g: Mapped[int] = mapped_column(Integer, nullable=False, default=500)
    per_step_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    per_parcel_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    per_km_minor: Mapped[int | None] = mapped_column(BigInteger)
    volumetric_divisor: Mapped[int] = mapped_column(Integer, nullable=False, default=5000)
    min_charge_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    fragile_surcharge_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    insurance_bps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tax_rate_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class ShipmentCharge(Base):
    __tablename__ = "shipment_charges"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_shipment_charges_org_id"),
        CheckConstraint(_in("status", CHARGE_STATUSES), name="ck_shipment_charges_status"),
        _currency("shipment_charges"),
        CheckConstraint("subtotal_minor >= 0 AND tax_minor >= 0 AND total_minor = subtotal_minor + tax_minor",
                        name="ck_shipment_charges_totals"),
        CheckConstraint("chargeable_weight_g >= actual_weight_g AND chargeable_weight_g >= volumetric_weight_g",
                        name="ck_shipment_charges_chargeable"),
        _fk(["shipment_id"], "shipments", "fk_shipment_charges_shipment"),
        _fk(["customer_id"], "customers", "fk_shipment_charges_customer"),
        _fk(["rate_card_id"], "rate_cards", "fk_shipment_charges_rate_card"),
        _fk(["invoice_id"], "invoices", "fk_shipment_charges_invoice"),
        Index("uq_shipment_charges_live", "shipment_id", unique=True,
              postgresql_where=text("status IN ('active', 'invoiced')"),
              sqlite_where=text("status IN ('active', 'invoiced')")),
        Index("ix_shipment_charges_org_customer", "organization_id", "customer_id", "status"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    shipment_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    rate_card_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    rate_card_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    service_type: Mapped[str] = mapped_column(String(16), nullable=False)
    zone_code: Mapped[str | None] = mapped_column(String(32))
    actual_weight_g: Mapped[int] = mapped_column(Integer, nullable=False)
    volumetric_weight_g: Mapped[int] = mapped_column(Integer, nullable=False)
    chargeable_weight_g: Mapped[int] = mapped_column(Integer, nullable=False)
    distance_m: Mapped[int | None] = mapped_column(Integer)
    lines: Mapped[list[Any]] = mapped_column(JSON, nullable=False)
    subtotal_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tax_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tax_rate_code: Mapped[str | None] = mapped_column(String(32))
    tax_breakdown: Mapped[list[Any]] = mapped_column(JSON, nullable=False)
    priced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    priced_by_user_id: Mapped[uuid.UUID | None] = _user_fk()
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    void_reason: Mapped[str | None] = mapped_column(String(300))


class DocumentSequence(Base):
    """Gap-free per-organization numbering for invoices and credit notes, allocated under a row lock."""
    __tablename__ = "document_sequences"
    __table_args__ = (CheckConstraint(_in("series", SERIES), name="ck_document_sequences_series"),
                      CheckConstraint("next_number > 0", name="ck_document_sequences_next"))
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), primary_key=True)
    series: Mapped[str] = mapped_column(String(8), primary_key=True)
    year: Mapped[int] = mapped_column(Integer, primary_key=True)
    next_number: Mapped[int] = mapped_column(Integer, nullable=False)


class Invoice(TimestampMixin, Base):
    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_invoices_org_id"),
        UniqueConstraint("organization_id", "number", name="uq_invoices_org_number"),
        CheckConstraint(_in("status", INVOICE_STATUSES), name="ck_invoices_status"),
        _currency("invoices"),
        CheckConstraint("total_minor = subtotal_minor + tax_minor", name="ck_invoices_total"),
        CheckConstraint("balance_minor = total_minor - amount_paid_minor - amount_credited_minor",
                        name="ck_invoices_balance"),
        CheckConstraint("balance_minor >= 0 AND amount_paid_minor >= 0 AND amount_credited_minor >= 0",
                        name="ck_invoices_non_negative"),
        CheckConstraint("status = 'draft' OR number IS NOT NULL", name="ck_invoices_number_when_issued"),
        _fk(["customer_id"], "customers", "fk_invoices_customer"),
        Index("ix_invoices_org_status_due", "organization_id", "status", "due_date"),
        Index("ix_invoices_org_customer", "organization_id", "customer_id", "issue_date"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    customer_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    number: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    issue_date: Mapped[date | None] = mapped_column(Date)
    due_date: Mapped[date | None] = mapped_column(Date)
    subtotal_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    tax_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    amount_paid_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    amount_credited_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    balance_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    billing_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    notes: Mapped[str | None] = mapped_column(String(1000))
    created_by_user_id: Mapped[uuid.UUID | None] = _user_fk()
    issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    issued_by_user_id: Mapped[uuid.UUID | None] = _user_fk()
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    void_reason: Mapped[str | None] = mapped_column(String(300))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_invoice_lines_org_id"),
        UniqueConstraint("invoice_id", "sequence", name="uq_invoice_lines_sequence"),
        CheckConstraint("quantity > 0 AND amount_minor >= 0 AND tax_minor >= 0 AND "
                        "total_minor = amount_minor + tax_minor", name="ck_invoice_lines_amounts"),
        _fk(["invoice_id"], "invoices", "fk_invoice_lines_invoice"),
        _fk(["shipment_charge_id"], "shipment_charges", "fk_invoice_lines_charge"),
        _fk(["shipment_id"], "shipments", "fk_invoice_lines_shipment"),
        Index("ix_invoice_lines_org_invoice", "organization_id", "invoice_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    invoice_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    shipment_charge_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    shipment_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    service_type: Mapped[str | None] = mapped_column(String(16))
    description: Mapped[str] = mapped_column(String(300), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    unit_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tax_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tax_rate_code: Mapped[str | None] = mapped_column(String(32))


class InvoiceLineTax(Base):
    __tablename__ = "invoice_line_taxes"
    __table_args__ = (
        CheckConstraint("rate_bps BETWEEN 0 AND 10000 AND taxable_minor >= 0 AND tax_minor >= 0",
                        name="ck_invoice_line_taxes_amounts"),
        _fk(["invoice_line_id"], "invoice_lines", "fk_invoice_line_taxes_line"),
        _fk(["invoice_id"], "invoices", "fk_invoice_line_taxes_invoice"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    invoice_line_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    invoice_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    rate_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    taxable_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tax_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)


class CreditNote(Base):
    __tablename__ = "credit_notes"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_credit_notes_org_id"),
        UniqueConstraint("organization_id", "number", name="uq_credit_notes_org_number"),
        _currency("credit_notes"),
        CheckConstraint("total_minor > 0 AND subtotal_minor >= 0 AND tax_minor >= 0 AND "
                        "total_minor = subtotal_minor + tax_minor", name="ck_credit_notes_amounts"),
        _fk(["invoice_id"], "invoices", "fk_credit_notes_invoice"),
        _fk(["customer_id"], "customers", "fk_credit_notes_customer"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    invoice_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    customer_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    number: Mapped[str] = mapped_column(String(32), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    subtotal_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tax_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    issue_date: Mapped[date] = mapped_column(Date, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    issued_by_user_id: Mapped[uuid.UUID | None] = _user_fk()


class Payment(Base):
    """A MANUALLY recorded receipt (``source='manual'``). Not a gateway transaction."""
    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_payments_org_id"),
        CheckConstraint(_in("method", PAYMENT_METHODS), name="ck_payments_method"),
        CheckConstraint(_in("status", PAYMENT_STATUSES), name="ck_payments_status"),
        CheckConstraint("source IN ('manual', 'gateway')", name="ck_payments_source"),
        CheckConstraint("amount_minor > 0", name="ck_payments_amount"),
        _currency("payments"),
        _fk(["customer_id"], "customers", "fk_payments_customer"),
        Index("ix_payments_org_received", "organization_id", "received_on"),
        Index("uq_payments_provider_reference", "organization_id", "provider", "provider_reference", unique=True,
              postgresql_where=text("provider_reference IS NOT NULL"),
              sqlite_where=text("provider_reference IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    customer_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    reference: Mapped[str | None] = mapped_column(String(100))
    received_on: Mapped[date] = mapped_column(Date, nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="recorded")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    provider: Mapped[str | None] = mapped_column(String(32))
    provider_reference: Mapped[str | None] = mapped_column(String(100))
    notes: Mapped[str | None] = mapped_column(String(500))
    recorded_by_user_id: Mapped[uuid.UUID | None] = _user_fk()
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    voided_by_user_id: Mapped[uuid.UUID | None] = _user_fk()
    void_reason: Mapped[str | None] = mapped_column(String(300))


class PaymentAllocation(Base):
    __tablename__ = "payment_allocations"
    __table_args__ = (
        CheckConstraint(_in("status", ALLOCATION_STATUSES), name="ck_payment_allocations_status"),
        CheckConstraint("amount_minor > 0", name="ck_payment_allocations_amount"),
        _fk(["payment_id"], "payments", "fk_payment_allocations_payment"),
        _fk(["invoice_id"], "invoices", "fk_payment_allocations_invoice"),
        Index("ix_payment_allocations_org_invoice", "organization_id", "invoice_id", "status"),
        Index("ix_payment_allocations_org_payment", "organization_id", "payment_id", "status"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    payment_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    invoice_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by_user_id: Mapped[uuid.UUID | None] = _user_fk()
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Refund(Base):
    __tablename__ = "refunds"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="ck_refunds_amount"),
        CheckConstraint(_in("method", PAYMENT_METHODS), name="ck_refunds_method"),
        _currency("refunds"),
        _fk(["payment_id"], "payments", "fk_refunds_payment"),
        Index("ix_refunds_org_refunded", "organization_id", "refunded_on"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    payment_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    refunded_on: Mapped[date] = mapped_column(Date, nullable=False)
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    reference: Mapped[str | None] = mapped_column(String(100))
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    recorded_by_user_id: Mapped[uuid.UUID | None] = _user_fk()
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
