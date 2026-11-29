"""Request schemas for customers and the customer portal (Phase 08)."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import Field, field_validator

from .identity import Strict, normalise_email, optional_phone
from .operations import ShipmentCreate


class CustomerIn(Strict):
    name: str = Field(min_length=1, max_length=160)
    customer_code: Optional[str] = Field(default=None, min_length=2, max_length=32)
    customer_type: Literal["business", "individual"] = "business"
    email: Optional[str] = None
    phone: Optional[str] = None
    tax_id: Optional[str] = Field(default=None, max_length=32)
    billing_line1: Optional[str] = Field(default=None, max_length=200)
    billing_line2: Optional[str] = Field(default=None, max_length=200)
    billing_city: Optional[str] = Field(default=None, max_length=100)
    billing_region: Optional[str] = Field(default=None, max_length=100)
    billing_postal_code: Optional[str] = Field(default=None, max_length=20)
    billing_country_code: Optional[str] = Field(default=None, min_length=2, max_length=2)
    currency: Optional[str] = Field(default=None, min_length=3, max_length=3)
    payment_terms_days: int = Field(default=15, ge=0, le=365)
    notes: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("email")
    @classmethod
    def _email(cls, v: Optional[str]) -> Optional[str]:
        return None if v in (None, "") else normalise_email(v)

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: Optional[str]) -> Optional[str]:
        return optional_phone(v)

    @field_validator("customer_code")
    @classmethod
    def _code(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip().upper()
        if not all(c.isalnum() or c in "-_" for c in v):
            raise ValueError("Customer code may contain letters, digits, - and _ only")
        return v

    @field_validator("currency", "billing_country_code")
    @classmethod
    def _upper_alpha(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if not v.isalpha():
            raise ValueError("Use letters only (ISO code)")
        return v.upper()


class CustomerUpdate(CustomerIn):
    name: Optional[str] = Field(default=None, min_length=1, max_length=160)  # type: ignore[assignment]
    customer_type: Optional[Literal["business", "individual"]] = None  # type: ignore[assignment]
    payment_terms_days: Optional[int] = Field(default=None, ge=0, le=365)  # type: ignore[assignment]
    status: Optional[Literal["active", "suspended", "archived"]] = None
    version: int = Field(ge=1)


class CustomerInvite(Strict):
    email: str
    role: Literal["customer_admin", "customer_user"] = "customer_user"

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return normalise_email(v)


class PortalShipmentRequest(ShipmentCreate):
    """Customers request shipments; ``customer_id`` and ``submit`` are server-controlled."""

    @field_validator("customer_id")
    @classmethod
    def _no_customer(cls, v):
        if v is not None:
            raise ValueError("customer_id is set by the server")
        return v


class PortalCancel(Strict):
    reason: str = Field(min_length=1, max_length=500)


class PortalAccountUpdate(Strict):
    phone: Optional[str] = None
    email: Optional[str] = None
    notify_status_updates: Optional[bool] = None

    @field_validator("email")
    @classmethod
    def _email(cls, v: Optional[str]) -> Optional[str]:
        return None if v in (None, "") else normalise_email(v)

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: Optional[str]) -> Optional[str]:
        return optional_phone(v)
