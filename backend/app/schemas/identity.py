"""Request schemas for authentication, organizations and memberships.

All models forbid unknown fields so clients cannot mass-assign server-owned
attributes (status, role on self, platform flags, organization ids...).
"""
from __future__ import annotations

import re
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..core.permissions import Role

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
_SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,61})[a-z0-9]$")
_PHONE = re.compile(r"^\+?[0-9 ()\-]{6,32}$")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def normalise_email(value: object) -> str:
    if not isinstance(value, str) or not _EMAIL.match(value.strip()) or len(value.strip()) > 254:
        raise ValueError("Enter a valid email address")
    return value.strip().lower()


def optional_phone(value: Optional[str]) -> Optional[str]:
    if value in (None, ""):
        return None
    if not _PHONE.match(value):
        raise ValueError("Enter a valid phone number (digits, spaces, +, -, parentheses)")
    return value


class RegisterRequest(Strict):
    email: str
    full_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=256)
    organization_name: Optional[str] = Field(default=None, max_length=120)

    @field_validator("email", mode="before")
    @classmethod
    def _valid_email(cls, v: object) -> str:
        return normalise_email(v)


class LoginRequest(Strict):
    email: str = Field(max_length=320)
    password: str = Field(min_length=1, max_length=256)


class ForgotPasswordRequest(Strict):
    email: str = Field(max_length=320)


class ResetPasswordRequest(Strict):
    token: str = Field(min_length=16, max_length=200)
    new_password: str = Field(min_length=1, max_length=256)


class ChangePasswordRequest(Strict):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


class TokenRequest(Strict):
    token: str = Field(min_length=16, max_length=200)


class UpdateProfileRequest(Strict):
    full_name: str = Field(min_length=1, max_length=120)


class OrganizationCreate(Strict):
    name: str = Field(min_length=2, max_length=120)
    slug: Optional[str] = Field(default=None, max_length=63)
    contact_email: Optional[str] = None
    contact_phone: Optional[str] = None
    country_code: Optional[str] = Field(default=None, min_length=2, max_length=2)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)

    @field_validator("slug")
    @classmethod
    def _slug(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v == "":
            return None
        v = v.lower()
        if not _SLUG.match(v):
            raise ValueError("Slug must be 3-63 lowercase letters, digits or hyphens")
        if v.startswith("legacy-"):
            raise ValueError("This slug prefix is reserved")
        return v

    @field_validator("contact_email")
    @classmethod
    def _contact_email(cls, v: Optional[str]) -> Optional[str]:
        return None if v in (None, "") else normalise_email(v)

    @field_validator("contact_phone")
    @classmethod
    def _phone(cls, v: Optional[str]) -> Optional[str]:
        return optional_phone(v)

    @field_validator("country_code")
    @classmethod
    def _country(cls, v: Optional[str]) -> Optional[str]:
        if v in (None, ""):
            return None
        if not v.isalpha():
            raise ValueError("Country code must be two letters (ISO 3166-1 alpha-2)")
        return v.upper()

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Unknown IANA time zone") from None
        return v


class OrganizationUpdate(OrganizationCreate):
    name: Optional[str] = Field(default=None, min_length=2, max_length=120)  # type: ignore[assignment]
    timezone: Optional[str] = Field(default=None, min_length=1, max_length=64)  # type: ignore[assignment]
    default_currency: Optional[str] = Field(default=None, min_length=3, max_length=3)
    default_service_type: Optional[str] = None

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: Optional[str]) -> Optional[str]:  # type: ignore[override]
        return None if v is None else OrganizationCreate._tz(v)

    @field_validator("default_currency")
    @classmethod
    def _currency(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if not v.isalpha():
            raise ValueError("Currency must be a 3-letter ISO 4217 code")
        return v.upper()

    @field_validator("default_service_type")
    @classmethod
    def _service(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in {"standard", "express", "same_day", "economy"}:
            raise ValueError("Unknown service type")
        return v


class MembershipUpdate(Strict):
    role: Role


class InvitationCreate(Strict):
    email: str
    role: Role

    @field_validator("email", mode="before")
    @classmethod
    def _valid_email(cls, v: object) -> str:
        return normalise_email(v)


class OrganizationStatusUpdate(Strict):
    status: str

    @field_validator("status")
    @classmethod
    def _status(cls, v: str) -> str:
        if v not in {"active", "suspended", "archived"}:
            raise ValueError("Status must be active, suspended or archived")
        return v
