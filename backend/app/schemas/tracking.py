"""Request schemas for courier operations, proof of delivery and exceptions (Phase 07)."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import Field, field_validator, model_validator

from .identity import Strict
from .operations import Coordinates, _utc

CourierActionName = Literal["start_run", "arrive", "depart", "pickup", "deliver", "delivery_failed", "skip_stop",
                            "report_exception", "return_to_depot"]
FailureReason = Literal["recipient_unavailable", "address_not_found", "refused", "access_denied", "damaged",
                        "not_attempted", "other"]
ExceptionType = Literal["recipient_unavailable", "address_issue", "damaged", "vehicle_issue", "delay", "refused",
                        "other"]
STOP_ACTIONS = {"arrive", "depart", "pickup", "deliver", "delivery_failed", "skip_stop"}


class ProofIn(Strict):
    recipient_name: str = Field(min_length=1, max_length=120)
    recipient_relationship: Optional[str] = Field(default=None, max_length=60)
    confirmed: bool
    signature_object_id: Optional[uuid.UUID] = None
    photo_object_id: Optional[uuid.UUID] = None
    notes: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _confirmed(self):
        if not self.confirmed:
            raise ValueError("Delivery must be confirmed by the recipient")
        return self


class CourierAction(Coordinates):
    action: CourierActionName
    stop_id: Optional[uuid.UUID] = None
    occurred_at: Optional[datetime] = None
    device_sent_at: Optional[datetime] = None
    idempotency_key: Optional[str] = Field(default=None, max_length=100)
    reason_code: Optional[FailureReason] = None
    exception_type: Optional[ExceptionType] = None
    notes: Optional[str] = Field(default=None, max_length=500)
    proof: Optional[ProofIn] = None

    @field_validator("occurred_at", "device_sent_at")
    @classmethod
    def _tz(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _utc(v)

    @model_validator(mode="after")
    def _requirements(self):
        if self.action in STOP_ACTIONS and self.stop_id is None:
            raise ValueError(f"{self.action} requires stop_id")
        if self.action == "deliver" and self.proof is None:
            raise ValueError("deliver requires proof of delivery (recipient name and confirmation)")
        if self.action == "delivery_failed" and self.reason_code is None:
            raise ValueError("delivery_failed requires reason_code")
        if self.action == "report_exception" and (self.exception_type is None or not self.notes):
            raise ValueError("report_exception requires exception_type and notes")
        if self.action == "skip_stop" and not self.notes:
            raise ValueError("skip_stop requires notes explaining why")
        return self


class CourierSync(Strict):
    actions: list[CourierAction] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _keys(self):
        keys = [a.idempotency_key for a in self.actions]
        if any(k is None for k in keys):
            raise ValueError("Every synchronised action needs an idempotency_key")
        if len(set(keys)) != len(keys):
            raise ValueError("idempotency_key values must be unique within a batch")
        return self


class ProofUpload(Strict):
    purpose: Literal["signature", "photo"]
    content_type: Literal["image/png", "image/jpeg"]
    data_base64: str = Field(min_length=8, max_length=990_000)


class ResolveException(Strict):
    note: str = Field(min_length=1, max_length=500)
