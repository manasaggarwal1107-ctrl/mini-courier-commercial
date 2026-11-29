"""Payment gateway readiness (Phase 09) - NO live gateway is integrated.

Payments are recorded manually today (``payments.source = 'manual'``). This module
defines the contract a future provider adapter must implement, plus a reusable,
tested webhook signature verifier, so a provider can be added without changing
the ledger model:

* ``PaymentProvider.create_payment_intent`` - would return a provider reference
  and a client token; never called today.
* Webhooks must be verified with :func:`verify_webhook_signature` (HMAC-SHA256
  over ``timestamp.payload`` with a replay window) BEFORE parsing.
* Provider events are applied idempotently: ``payments`` has a partial unique
  index on (organization_id, provider, provider_reference), so a redelivered
  webhook cannot create a second payment.

Enabling a real provider requires explicit owner approval, a sandbox account,
credentials in the host secret store and a reviewed adapter. Until then
:class:`NoPaymentProvider` is the only implementation and the webhook endpoint
answers 404 ``payment_provider_not_configured``.
"""
from __future__ import annotations

import hashlib
import hmac
import time
from typing import Protocol

from .errors import ApiError


class PaymentProvider(Protocol):
    name: str

    def create_payment_intent(self, *, amount_minor: int, currency: str, reference: str) -> dict: ...


class NoPaymentProvider:
    name = "none"

    def create_payment_intent(self, *, amount_minor: int, currency: str, reference: str) -> dict:
        raise ApiError(404, "payment_provider_not_configured", "No payment gateway is configured; record payments manually")


def verify_webhook_signature(secret: str, payload: bytes, signature: str, timestamp: str, *,
                             tolerance_s: int = 300, now: float | None = None) -> bool:
    """Constant-time HMAC-SHA256 check of ``f"{timestamp}.{payload}"`` with a replay window."""
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    current = time.time() if now is None else now
    if abs(current - ts) > tolerance_s:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or "")


def webhook(ctx) -> None:
    raise ApiError(404, "payment_provider_not_configured", "No payment provider is configured")
