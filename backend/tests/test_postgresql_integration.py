"""Opt-in PostgreSQL integration checks for a disposable local test database.

Set COURIER_TEST_DATABASE_URL explicitly; this module never targets the normal
development URL by itself and rejects non-loopback/non-test database names.
"""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.testclient import TestClient

from app.core.settings import AppSettings
from app.db.engine import build_engine, build_session_factory, verify_database
from app.db.identity import Organization
from app.db.models import LocationRecord
from app.db.tenancy import tenant_sessionmaker
from app.main import create_app
from pg_guard import disposable_pg_url


TEST_DATABASE_URL = os.getenv("COURIER_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DATABASE_URL, reason="requires an explicitly selected disposable PostgreSQL test database")


def _test_url() -> str:
    assert TEST_DATABASE_URL is not None
    # Same safety rules as before (driver, loopback, generated name); the port now follows
    # POSTGRES_PORT (local default 55433, CI 5432) instead of assuming the local default.
    return disposable_pg_url(TEST_DATABASE_URL)


def test_postgresql_transactions_constraints_and_repository_roundtrip() -> None:
    engine = build_engine(_test_url(), "test")
    sessions = build_session_factory(engine)
    suffix = uuid.uuid4().hex[:12]
    committed_name = f"pg-it-{suffix}"
    rolled_back_name = f"pg-rollback-{suffix}"
    org_id = uuid.uuid4()
    sessions = tenant_sessionmaker(sessions, org_id)   # Phase 12: tenant rows are visible only under RLS context
    try:
        verify_database(engine)
        with sessions.begin() as session:
            session.add(Organization(id=org_id, name="PG integration", slug=f"pg-it-{suffix}", settings={}))
        with sessions.begin() as session:
            session.add(LocationRecord(organization_id=org_id, name=committed_name, x=Decimal("10"), y=Decimal("20")))
        with sessions() as session:
            assert session.scalar(select(LocationRecord.id).where(LocationRecord.name == committed_name)) is not None

        with pytest.raises(RuntimeError, match="force rollback"):
            with sessions.begin() as session:
                session.add(LocationRecord(organization_id=org_id, name=rolled_back_name, x=Decimal("11"), y=Decimal("21")))
                raise RuntimeError("force rollback")
        with sessions() as session:
            assert session.scalar(select(LocationRecord.id).where(LocationRecord.name == rolled_back_name)) is None

        with pytest.raises(IntegrityError):
            with sessions.begin() as session:
                session.add(LocationRecord(organization_id=org_id, name=committed_name, x=Decimal("12"), y=Decimal("22")))
                session.flush()
        with pytest.raises(IntegrityError):
            with sessions.begin() as session:
                session.add(LocationRecord(organization_id=org_id, name=f"pg-bad-range-{suffix}", x=Decimal("101"), y=Decimal("1")))
                session.flush()
    finally:
        with sessions.begin() as session:
            session.query(LocationRecord).filter(
                LocationRecord.name.in_([committed_name, rolled_back_name, f"pg-bad-range-{suffix}"])
            ).delete(synchronize_session=False)
        engine.dispose()


def test_postgresql_backed_application_lifecycle_and_readiness() -> None:
    app = create_app(settings=AppSettings(environment="test", database_url=_test_url()))
    with TestClient(app) as client:
        live = client.get("/api/v1/health/live")
        ready = client.get("/api/v1/health/ready")
        assert live.status_code == 200
        assert live.json()["status"] == "live"
        assert ready.status_code == 200
        assert ready.json() == {"status": "ready", "database": "available"}
