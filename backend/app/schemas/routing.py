"""Request schemas for depots and route optimisation (Phase 06)."""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional

from pydantic import Field, field_validator, model_validator

from .identity import Strict
from .operations import _decimals, _utc

MAX_RUN_SHIPMENTS = 150
MAX_RUN_DISPATCHES = 15


class DepotIn(Strict):
    name: str = Field(min_length=1, max_length=120)
    line1: str = Field(min_length=1, max_length=200)
    city: str = Field(min_length=1, max_length=100)
    region: Optional[str] = Field(default=None, max_length=100)
    postal_code: Optional[str] = Field(default=None, max_length=20)
    country_code: str = Field(min_length=2, max_length=2)
    latitude: Decimal = Field(ge=-90, le=90)
    longitude: Decimal = Field(ge=-180, le=180)
    active: bool = True

    @field_validator("latitude", "longitude")
    @classmethod
    def _coords(cls, v: Decimal) -> Decimal:
        return _decimals(v, 6, "Coordinates")

    @field_validator("country_code")
    @classmethod
    def _country(cls, v: str) -> str:
        if not v.isalpha():
            raise ValueError("Country code must be two letters (ISO 3166-1 alpha-2)")
        return v.upper()


class DepotUpdate(DepotIn):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)  # type: ignore[assignment]
    line1: Optional[str] = Field(default=None, min_length=1, max_length=200)  # type: ignore[assignment]
    city: Optional[str] = Field(default=None, min_length=1, max_length=100)  # type: ignore[assignment]
    country_code: Optional[str] = Field(default=None, min_length=2, max_length=2)  # type: ignore[assignment]
    latitude: Optional[Decimal] = Field(default=None, ge=-90, le=90)  # type: ignore[assignment]
    longitude: Optional[Decimal] = Field(default=None, ge=-180, le=180)  # type: ignore[assignment]
    active: Optional[bool] = None  # type: ignore[assignment]

    @field_validator("latitude", "longitude")
    @classmethod
    def _coords(cls, v: Optional[Decimal]) -> Optional[Decimal]:  # type: ignore[override]
        return None if v is None else _decimals(v, 6, "Coordinates")

    @field_validator("country_code")
    @classmethod
    def _country(cls, v: Optional[str]) -> Optional[str]:  # type: ignore[override]
        return None if v is None else DepotIn._country(v)

    @model_validator(mode="after")
    def _pair(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Update latitude and longitude together")
        return self


class RoutePlanCreate(Strict):
    dispatch_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_RUN_DISPATCHES)
    # Additional unassigned shipments the optimiser may allocate to these dispatches.
    shipment_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_RUN_SHIPMENTS)
    depot_id: uuid.UUID
    method: Literal["auto", "savings", "insertion", "nearest_neighbour"] = "auto"
    start_at: Optional[datetime] = None
    pickup_service_minutes: int = Field(default=5, ge=0, le=240)
    delivery_service_minutes: int = Field(default=5, ge=0, le=240)
    max_route_minutes: Optional[int] = Field(default=None, ge=10, le=1440)
    note: Optional[str] = Field(default=None, max_length=500)

    @field_validator("start_at")
    @classmethod
    def _tz(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _utc(v)


class ReoptimizeRequest(Strict):
    depot_id: Optional[uuid.UUID] = None
    method: Literal["auto", "savings", "insertion", "nearest_neighbour"] = "auto"
    start_at: Optional[datetime] = None
    pickup_service_minutes: int = Field(default=5, ge=0, le=240)
    delivery_service_minutes: int = Field(default=5, ge=0, le=240)
    max_route_minutes: Optional[int] = Field(default=None, ge=10, le=1440)

    @field_validator("start_at")
    @classmethod
    def _tz(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _utc(v)


class PlanDecision(Strict):
    note: Optional[str] = Field(default=None, max_length=500)
