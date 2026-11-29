"""Phase 13-15 tables: AI audit trail, integrations (API keys, webhooks) and SaaS commercial model.

Tenant tables follow the house rules: ``organization_id`` + ``UNIQUE (organization_id, id)``
+ composite foreign keys, and PostgreSQL RLS (migrations 0010-0012 list them in RLS_TABLES).
Global tables: ``plans`` (the platform's plan catalogue) and ``billing_events``
(provider webhook dedupe, written before any tenant is known).
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index,
                        Integer, JSON, String, UniqueConstraint, Uuid)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, in_clause as _in, organization_fk


def _fk(columns: list[str], table: str, name: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["organization_id", *columns], [f"{table}.organization_id", f"{table}.id"],
                                ondelete="RESTRICT", name=name)


# ------------------------------------------------------------------- Phase 13
AI_FEATURES = ("eta_risk", "exception_triage", "analytics_question", "volume_forecast")
AI_APPROVAL = ("not_required", "pending", "approved", "rejected")


class AiAuditRecord(Base):
    """One row per AI-assisted output: who asked, on what data (ids only), how, what came out, who decided."""
    __tablename__ = "ai_audit_records"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_ai_audit_records_org_id"),
        CheckConstraint(_in("feature", AI_FEATURES), name="ck_ai_audit_records_feature"),
        CheckConstraint(_in("approval_status", AI_APPROVAL), name="ck_ai_audit_records_approval"),
        Index("ix_ai_audit_records_org_created", "organization_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    feature: Mapped[str] = mapped_column(String(32), nullable=False)
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    input_refs: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)   # record ids, never raw PII
    provider: Mapped[str] = mapped_column(String(40), nullable=False)          # rules | mock | <live provider>
    model_version: Mapped[str] = mapped_column(String(80), nullable=False)
    output: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    confidence: Mapped[str | None] = mapped_column(String(16))
    data_quality: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    recommended_action: Mapped[str | None] = mapped_column(String(40))
    approval_status: Mapped[str] = mapped_column(String(16), nullable=False, default="not_required")
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(String(500))
    final_action: Mapped[str | None] = mapped_column(String(60))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# ------------------------------------------------------------------- Phase 14
API_KEY_SCOPES = ("shipments:read", "shipments:write", "tracking:read", "dispatch:read", "analytics:read")
WEBHOOK_EVENTS = ("shipment.status_changed", "shipment.created", "dispatch.completed", "invoice.issued")
DELIVERY_STATUSES = ("succeeded", "failed")


class ApiKey(Base):
    """Organization API key. Only a SHA-256 digest and a display prefix are stored."""
    __tablename__ = "api_keys"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_api_keys_org_id"),
        UniqueConstraint("key_hash", name="uq_api_keys_hash"),
        Index("ix_api_keys_org", "organization_id", "revoked_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WebhookEndpoint(Base):
    """Subscriber URL. The signing secret is DERIVED (HMAC of a server key and id+generation), never stored."""
    __tablename__ = "webhook_endpoints"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_webhook_endpoints_org_id"),
        CheckConstraint("secret_generation > 0", name="ck_webhook_endpoints_generation"),
        Index("ix_webhook_endpoints_org", "organization_id", "active"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str | None] = mapped_column(String(200))
    events: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    secret_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    disabled_reason: Mapped[str | None] = mapped_column(String(200))


class WebhookDelivery(Base):
    """One row per delivery ATTEMPT (append-only history); the job carries the retry state."""
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_webhook_deliveries_org_id"),
        CheckConstraint(_in("status", DELIVERY_STATUSES), name="ck_webhook_deliveries_status"),
        _fk(["endpoint_id"], "webhook_endpoints", "fk_webhook_deliveries_endpoint"),
        Index("ix_webhook_deliveries_endpoint", "organization_id", "endpoint_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    endpoint_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    response_status: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(String(300))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# ------------------------------------------------------------------- Phase 15
SUBSCRIPTION_STATUSES = ("trialing", "active", "past_due", "suspended", "cancelled")
USAGE_METRICS = ("shipments", "api_requests", "ai_requests", "webhook_deliveries", "storage_bytes")


class Plan(Base):
    """Global plan catalogue. Prices are CONCEPTS until the owner approves them (``price_status``)."""
    __tablename__ = "plans"
    __table_args__ = (
        UniqueConstraint("code", name="uq_plans_code"),
        CheckConstraint(_in("price_status", ("draft", "approved")), name="ck_plans_price_status"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    monthly_price_minor: Mapped[int | None] = mapped_column(BigInteger)
    annual_price_minor: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    price_status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    limits: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)     # metric -> int | null
    features: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)   # feature -> bool
    support_level: Mapped[str] = mapped_column(String(32), nullable=False, default="community")
    public: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class Subscription(Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_subscriptions_org_id"),
        UniqueConstraint("organization_id", name="uq_subscriptions_org"),
        CheckConstraint(_in("status", SUBSCRIPTION_STATUSES), name="ck_subscriptions_status"),
        CheckConstraint(_in("billing_interval", ("month", "year")), name="ck_subscriptions_interval"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    plan_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("plans.id", ondelete="RESTRICT"), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    billing_interval: Mapped[str] = mapped_column(String(8), nullable=False, default="month")
    trial_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    current_period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    current_period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    past_due_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    pending_plan_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("plans.id", ondelete="RESTRICT"))
    provider: Mapped[str] = mapped_column(String(24), nullable=False, default="none")
    provider_reference: Mapped[str | None] = mapped_column(String(120))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class UsageRecord(Base):
    """Metering. ``kind='event'`` rows are idempotent by dedupe_key (a retried request never counts
    twice); ``kind='counter'`` rows aggregate high-volume metrics per day (api_requests)."""
    __tablename__ = "usage_records"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_usage_records_org_id"),
        UniqueConstraint("organization_id", "metric", "dedupe_key", name="uq_usage_records_dedupe"),
        CheckConstraint(_in("metric", USAGE_METRICS), name="ck_usage_records_metric"),
        CheckConstraint(_in("kind", ("event", "counter")), name="ck_usage_records_kind"),
        CheckConstraint("quantity >= 0", name="ck_usage_records_quantity"),
        Index("ix_usage_records_org_metric_time", "organization_id", "metric", "occurred_on"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    metric: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False, default="event")
    dedupe_key: Mapped[str] = mapped_column(String(120), nullable=False)
    quantity: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)
    occurred_on: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SupportAccessGrant(Base):
    """Time-limited, read-only support access granted by an organization owner/admin to platform staff."""
    __tablename__ = "support_access_grants"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_support_access_grants_org_id"),
        Index("ix_support_access_grants_org", "organization_id", "expires_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    granted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OrganizationRequest(Base):
    """Owner requests that need human processing: data export, account closure."""
    __tablename__ = "organization_requests"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_organization_requests_org_id"),
        CheckConstraint(_in("request_type", ("data_export", "account_closure")), name="ck_organization_requests_type"),
        CheckConstraint(_in("status", ("open", "completed", "withdrawn")), name="ck_organization_requests_status"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = organization_fk()
    request_type: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    reason: Mapped[str | None] = mapped_column(String(500))
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BillingEvent(Base):
    """Processed subscription-billing provider events (global dedupe; provider + event id)."""
    __tablename__ = "billing_events"
    __table_args__ = (UniqueConstraint("provider", "event_id", name="uq_billing_events_provider_event"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(24), nullable=False)
    event_id: Mapped[str] = mapped_column(String(120), nullable=False)
    event_type: Mapped[str] = mapped_column(String(60), nullable=False)
    organization_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="SET NULL"))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    outcome: Mapped[str] = mapped_column(String(40), nullable=False)
