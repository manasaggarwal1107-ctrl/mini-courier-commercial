"""Request schemas for pricing, tax, invoicing and payments (Phase 09). Money = integer minor units."""
from __future__ import annotations

import uuid
from datetime import date
from typing import Literal, Optional

from pydantic import Field, field_validator, model_validator

from .identity import Strict

MAX_MINOR = 10**13
Currency = Field(min_length=3, max_length=3)
ServiceType = Literal["standard", "express", "same_day", "economy"]
PaymentMethod = Literal["bank_transfer", "upi", "cash", "cheque", "card_manual", "other"]


def _code(v: str) -> str:
    v = v.strip().upper()
    if not v or not all(c.isalnum() or c in "-_" for c in v):
        raise ValueError("Codes may contain letters, digits, - and _ only")
    return v


def _cur(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    if not v.isalpha():
        raise ValueError("Currency must be a 3-letter ISO 4217 code")
    return v.upper()


class TaxComponentIn(Strict):
    name: str = Field(min_length=1, max_length=40)
    rate_bps: int = Field(ge=0, le=10_000)


class TaxRateIn(Strict):
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=500)
    components: list[TaxComponentIn] = Field(min_length=1, max_length=5)

    @field_validator("code")
    @classmethod
    def _c(cls, v: str) -> str:
        return _code(v)


class TaxRateUpdate(Strict):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=500)
    active: Optional[bool] = None


class ZoneRuleIn(Strict):
    country_code: str = Field(min_length=2, max_length=2)
    region: Optional[str] = Field(default=None, max_length=100)
    city: Optional[str] = Field(default=None, max_length=100)
    postal_prefix: Optional[str] = Field(default=None, max_length=20)

    @field_validator("country_code")
    @classmethod
    def _country(cls, v: str) -> str:
        if not v.isalpha():
            raise ValueError("Country code must be two letters")
        return v.upper()


class ZoneIn(Strict):
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=120)
    rules: list[ZoneRuleIn] = Field(min_length=1, max_length=200)

    @field_validator("code")
    @classmethod
    def _c(cls, v: str) -> str:
        return _code(v)


class RateCardIn(Strict):
    name: str = Field(min_length=1, max_length=120)
    service_type: ServiceType
    customer_id: Optional[uuid.UUID] = None
    zone_id: Optional[uuid.UUID] = None
    currency: str = Currency
    base_fee_minor: int = Field(default=0, ge=0, le=MAX_MINOR)
    included_weight_g: int = Field(default=0, ge=0, le=2_000_000)
    weight_step_g: int = Field(default=500, ge=1, le=1_000_000)
    per_step_minor: int = Field(default=0, ge=0, le=MAX_MINOR)
    per_parcel_minor: int = Field(default=0, ge=0, le=MAX_MINOR)
    per_km_minor: Optional[int] = Field(default=None, ge=0, le=MAX_MINOR)
    volumetric_divisor: int = Field(default=5000, ge=1000, le=10_000)
    min_charge_minor: int = Field(default=0, ge=0, le=MAX_MINOR)
    fragile_surcharge_minor: int = Field(default=0, ge=0, le=MAX_MINOR)
    insurance_bps: int = Field(default=0, ge=0, le=10_000)
    tax_rate_id: Optional[uuid.UUID] = None
    active: bool = True

    @field_validator("currency")
    @classmethod
    def _cu(cls, v: str) -> str:
        return _cur(v)  # type: ignore[return-value]


class RateCardUpdate(Strict):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    active: Optional[bool] = None
    version: int = Field(ge=1)


class QuoteRequest(Strict):
    shipment_id: uuid.UUID


class InvoiceCreate(Strict):
    customer_id: uuid.UUID
    charge_ids: Optional[list[uuid.UUID]] = Field(default=None, max_length=500)
    notes: Optional[str] = Field(default=None, max_length=1000)


class InvoiceIssue(Strict):
    issue_date: Optional[date] = None
    due_date: Optional[date] = None

    @model_validator(mode="after")
    def _dates(self):
        if self.issue_date and self.due_date and self.due_date < self.issue_date:
            raise ValueError("Due date cannot be before the issue date")
        return self


class VoidRequest(Strict):
    reason: str = Field(min_length=1, max_length=300)


class CreditNoteCreate(Strict):
    amount_minor: Optional[int] = Field(default=None, gt=0, le=MAX_MINOR)
    full_balance: bool = False
    reason: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def _amount(self):
        if (self.amount_minor is None) == (not self.full_balance):
            raise ValueError("Provide either amount_minor or full_balance=true")
        return self


class AllocationIn(Strict):
    invoice_id: uuid.UUID
    amount_minor: int = Field(gt=0, le=MAX_MINOR)


class PaymentCreate(Strict):
    customer_id: uuid.UUID
    method: PaymentMethod
    reference: Optional[str] = Field(default=None, max_length=100)
    received_on: date
    amount_minor: int = Field(gt=0, le=MAX_MINOR)
    currency: str = Currency
    notes: Optional[str] = Field(default=None, max_length=500)
    allocations: list[AllocationIn] = Field(default_factory=list, max_length=100)

    @field_validator("currency")
    @classmethod
    def _cu(cls, v: str) -> str:
        return _cur(v)  # type: ignore[return-value]


class AllocationRequest(Strict):
    allocations: list[AllocationIn] = Field(min_length=1, max_length=100)


class RefundCreate(Strict):
    amount_minor: int = Field(gt=0, le=MAX_MINOR)
    refunded_on: date
    method: PaymentMethod
    reference: Optional[str] = Field(default=None, max_length=100)
    reason: str = Field(min_length=1, max_length=300)
