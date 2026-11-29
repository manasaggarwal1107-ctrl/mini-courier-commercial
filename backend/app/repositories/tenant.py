"""Tenant-scoped data access.

All reads/writes of organization-owned business records go through
``TenantRepository``, whose every query is filtered by the organization id taken
from the server-resolved membership. There is deliberately no method that loads
a tenant-owned row by primary key alone, which removes the IDOR foot-gun.
"""
from __future__ import annotations

import uuid
from typing import Any, Iterable, Optional, Type, TypeVar

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from ..errors import ApiError

T = TypeVar("T")


class TenantRepository:
    def __init__(self, db: Session, organization_id: uuid.UUID) -> None:
        if organization_id is None:
            raise RuntimeError("TenantRepository requires a resolved organization id")
        self.db = db
        self.organization_id = organization_id

    def select(self, model: Type[T], *criteria: Any) -> Select[tuple[T]]:
        return select(model).where(model.organization_id == self.organization_id, *criteria)  # type: ignore[attr-defined]

    def get(self, model: Type[T], record_id: uuid.UUID, *, lock: bool = False) -> Optional[T]:
        stmt = self.select(model, model.id == record_id)  # type: ignore[attr-defined]
        if lock:
            stmt = stmt.with_for_update(of=model)  # lock only the tenant row, never eager-joined tables
        return self.db.scalar(stmt)

    def require(self, model: Type[T], record_id: uuid.UUID, label: str, *, lock: bool = False) -> T:
        row = self.get(model, record_id, lock=lock)
        if row is None:
            # Foreign-tenant and missing rows are indistinguishable to the caller.
            raise ApiError(404, f"{label}_not_found", f"{label.replace('_', ' ').capitalize()} not found")
        return row

    def get_many(self, model: Type[T], ids: Iterable[uuid.UUID], *, lock: bool = False) -> list[T]:
        ids = list(ids)
        if not ids:
            return []
        stmt = self.select(model, model.id.in_(ids)).order_by(model.id)  # type: ignore[attr-defined]
        if lock:
            stmt = stmt.with_for_update(of=model)  # lock only the tenant row, never eager-joined tables
        return list(self.db.scalars(stmt))

    def count(self, stmt: Select[Any]) -> int:
        return int(self.db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0)

    def add(self, row: T) -> T:
        row.organization_id = self.organization_id  # type: ignore[attr-defined]
        self.db.add(row)
        return row
