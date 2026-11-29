"""Cross-organization listing of the signed-in user's OWN customer portal accounts.

``customer_accounts`` is an identity table (no RLS); ``customers`` is tenant data
under RLS. Each customer row is therefore read inside a ``tenant_scope`` of the
organization named by a verified active account of this very user - never by a
client-supplied id.
"""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.customers import Customer, CustomerAccount
from ..db.identity import Organization
from ..db.tenancy import tenant_scope


def own_customer_accounts(db: Session, user_id: uuid.UUID, *, active_orgs_only: bool) -> list[tuple[Any, Any, Any]]:
    stmt = (select(CustomerAccount, Organization).join(Organization, Organization.id == CustomerAccount.organization_id)
            .where(CustomerAccount.user_id == user_id, CustomerAccount.status == "active")
            .order_by(CustomerAccount.created_at))
    if active_orgs_only:
        stmt = stmt.where(Organization.status == "active")
    out = []
    for account, org in db.execute(stmt).all():
        with tenant_scope(db, org.id):
            customer = db.scalar(select(Customer).where(Customer.organization_id == org.id,
                                                        Customer.id == account.customer_id))
        if customer is not None:
            out.append((account, customer, org))
    return out
