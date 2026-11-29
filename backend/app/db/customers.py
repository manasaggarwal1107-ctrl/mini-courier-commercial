"""Customer identity and portal access (Phase 08) plus the background job queue.

A *customer* is a business record owned by one courier organization. Portal
logins reuse the shared ``users`` table for authentication, but customer access
is granted ONLY through ``customer_accounts`` (user <-> customer, per
organization). Staff memberships and customer accounts are separate grants: a
membership never implies portal access and a customer account never implies any
staff permission.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, JSON, String,
                        UniqueConstraint, Uuid)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, in_clause as _in, organization_fk

CUSTOMER_STATUSES = ("active", "suspended", "archived")
CUSTOMER_TYPES = ("business", "individual")
CUSTOMER_ACCOUNT_ROLES = ("customer_admin", "customer_user")
CUSTOMER_ACCOUNT_STATUSES = ("active", "revoked")
JOB_STATUSES = ("queued", "running", "succeeded", "failed", "skipped")
JOB_TYPES = ("shipment_status_notification", "webhook_delivery")


def _fk(columns: list[str], table: str, name: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["organization_id", *columns], [f"{table}.organization_id", f"{table}.id"],
                                ondelete="RESTRICT", name=name)


class Customer(TimestampMixin, Base):
    __tablename__ = "customers"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_customers_org_id"),
        UniqueConstraint("organization_id", "customer_code", name="uq_customers_org_code"),
        CheckConstraint(_in("status", CUSTOMER_STATUSES), name="ck_customers_status"),
        CheckConstraint(_in("customer_type", CUSTOMER_TYPES), name="ck_customers_type"),
        CheckConstraint("length(currency) = 3", name="ck_customers_currency"),
        CheckConstraint("payment_terms_days BETWEEN 0 AND 365", name="ck_customers_terms"),
        CheckConstraint("billing_country_code IS NULL OR length(billing_country_code) = 2",
                        name="ck_customers_country"),
        Index("ix_customers_org_name", "organization_id", "name"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    customer_code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    customer_type: Mapped[str] = mapped_column(String(16), nullable=False, default="business")
    email: Mapped[str | None] = mapped_column(String(254))
    phone: Mapped[str | None] = mapped_column(String(32))
    tax_id: Mapped[str | None] = mapped_column(String(32))
    billing_line1: Mapped[str | None] = mapped_column(String(200))
    billing_line2: Mapped[str | None] = mapped_column(String(200))
    billing_city: Mapped[str | None] = mapped_column(String(100))
    billing_region: Mapped[str | None] = mapped_column(String(100))
    billing_postal_code: Mapped[str | None] = mapped_column(String(20))
    billing_country_code: Mapped[str | None] = mapped_column(String(2))
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    payment_terms_days: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    notes: Mapped[str | None] = mapped_column(String(1000))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class CustomerAccount(TimestampMixin, Base):
    __tablename__ = "customer_accounts"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_customer_accounts_org_id"),
        UniqueConstraint("organization_id", "user_id", name="uq_customer_accounts_org_user"),
        CheckConstraint(_in("role", CUSTOMER_ACCOUNT_ROLES), name="ck_customer_accounts_role"),
        CheckConstraint(_in("status", CUSTOMER_ACCOUNT_STATUSES), name="ck_customer_accounts_status"),
        _fk(["customer_id"], "customers", "fk_customer_accounts_customer"),
        Index("ix_customer_accounts_user", "user_id", "status"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    customer_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="customer_user")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    notification_prefs: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    invited_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CustomerInvitation(TimestampMixin, Base):
    __tablename__ = "customer_invitations"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_customer_invitations_token"),
        CheckConstraint(_in("role", CUSTOMER_ACCOUNT_ROLES), name="ck_customer_invitations_role"),
        CheckConstraint("email = lower(email)", name="ck_customer_invitations_email_lower"),
        _fk(["customer_id"], "customers", "fk_customer_invitations_customer"),
        Index("ix_customer_invitations_org_email", "organization_id", "email"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    customer_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    invited_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BackgroundJob(Base):
    """Durable, tenant-scoped job queue (PostgreSQL ``FOR UPDATE SKIP LOCKED`` claiming).

    Jobs carry their organization id; the worker processes every job inside that
    organization's scope only. ``dedupe_key`` makes enqueueing idempotent.
    """
    __tablename__ = "background_jobs"
    __table_args__ = (
        UniqueConstraint("organization_id", "job_type", "dedupe_key", name="uq_background_jobs_dedupe"),
        CheckConstraint(_in("status", JOB_STATUSES), name="ck_background_jobs_status"),
        CheckConstraint(_in("job_type", JOB_TYPES), name="ck_background_jobs_type"),
        CheckConstraint("attempts >= 0 AND max_attempts > 0", name="ck_background_jobs_attempts"),
        Index("ix_background_jobs_status_run_after", "status", "run_after"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    job_type: Mapped[str] = mapped_column(String(40), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(120), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(500))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
