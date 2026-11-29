"""Idempotent request handling for retried mutating requests (courier actions, payments, ...).

Contract (per authenticated user and scope):
* The client sends ``Idempotency-Key: <8-100 chars [A-Za-z0-9._:-]>`` (or an
  ``idempotency_key`` body field for batch items).
* First request: a placeholder record is inserted in a SAVEPOINT before the
  effect runs, so a concurrent duplicate blocks on the unique index; the final
  response is stored in the same transaction as the effect. If the effect fails,
  the whole transaction (record included) rolls back and the key can be retried.
* Replay with the same key and identical request: the stored response is
  returned with ``Idempotent-Replayed: true`` and NO effect is re-applied.
* Same key, different request body/path: 422 ``idempotency_key_reused``.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..db.tracking import IdempotencyRecord
from ..errors import ApiError
from .framework import Ctx, Result, utcnow

KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{8,100}$")


def request_hash(path: str, body: Any) -> str:
    canonical = json.dumps({"path": path, "body": body}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def header_key(ctx: Ctx) -> Optional[str]:
    return ctx.headers.get("idempotency-key")


def _lookup(ctx: Ctx, scope: str, key: str) -> Optional[IdempotencyRecord]:
    return ctx.db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.user_id == ctx.user_id,
                                                         IdempotencyRecord.scope == scope,
                                                         IdempotencyRecord.idempotency_key == key))


def _replay(record: IdempotencyRecord, digest: str) -> Result:
    if record.request_hash != digest:
        raise ApiError(422, "idempotency_key_reused",
                       "This idempotency key was already used for a different request")
    if record.response_status == 0:
        raise ApiError(409, "idempotency_in_progress", "The original request is still being processed; retry shortly")
    return Result(record.response_body, record.response_status, headers={"Idempotent-Replayed": "true"})


def run_idempotent(ctx: Ctx, scope: str, key: Optional[str], identity: Any, effect: Callable[[], Result], *,
                   required: bool = True) -> Result:
    if key is None:
        if required:
            raise ApiError(422, "idempotency_key_required", "Send an Idempotency-Key header so retries are safe")
        return effect()
    if not KEY_PATTERN.match(key):
        raise ApiError(422, "invalid_idempotency_key", "Idempotency keys are 8-100 characters of A-Z, a-z, 0-9, . _ : -")
    digest = request_hash(scope, identity)
    existing = _lookup(ctx, scope, key)
    if existing is not None:
        return _replay(existing, digest)
    record = IdempotencyRecord(organization_id=ctx.organization.id if ctx.organization else None,
                               user_id=ctx.user_id, scope=scope, idempotency_key=key, request_hash=digest,
                               response_status=0, response_body={}, created_at=utcnow())
    try:
        with ctx.db.begin_nested():
            ctx.db.add(record)
            ctx.db.flush()
    except IntegrityError:
        existing = _lookup(ctx, scope, key)
        if existing is None:
            raise ApiError(409, "idempotency_in_progress", "A request with this key is being processed; retry") from None
        return _replay(existing, digest)
    result = effect()
    record.response_status, record.response_body = result.status, result.data
    ctx.db.flush()
    return result
