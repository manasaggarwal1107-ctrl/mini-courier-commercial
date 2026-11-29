"""Phase 12: PostgreSQL Row-Level Security, verified as the real restricted runtime role.

``scripts/run-postgres-tests.ps1`` connects the application (and therefore every
test in the suite) as a generated ``<db>_app`` role: NOSUPERUSER, NOBYPASSRLS,
owns nothing. ``COURIER_TEST_ADMIN_DATABASE_URL`` is the owner/migration role.
"""
from __future__ import annotations

import importlib.util
import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import QueuePool

import app.db.models  # noqa: F401  (registers every mapped table on Base.metadata)
from app.db.base import Base
from app.db.tenancy import (RLS_CHILD_TABLES, RLS_EXEMPT_TABLES, RLS_TENANT_TABLES, runtime_role_report,
                            tenant_sessionmaker)

ADMIN_URL = os.getenv("COURIER_TEST_ADMIN_DATABASE_URL")


def _migration():
    path = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "20261129_0009_row_level_security.py"
    spec = importlib.util.spec_from_file_location("rls_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


# ------------------------------------------------------------ coverage (any DB)
def test_every_tenant_table_is_covered_by_rls_or_explicitly_exempt():
    later = {t for m in _later_rls_migrations() for t in m}
    for table in Base.metadata.sorted_tables:
        if "organization_id" in table.c:
            assert (table.name in RLS_TENANT_TABLES or table.name in RLS_EXEMPT_TABLES or table.name in later), \
                f"{table.name} has organization_id but no RLS policy or documented exemption"
    for child in RLS_CHILD_TABLES:
        assert child in Base.metadata.tables


def test_migration_lists_match_the_runtime_lists():
    m = _migration()
    assert tuple(m.TENANT_TABLES) == RLS_TENANT_TABLES
    assert set(m.CHILD_TABLES) == set(RLS_CHILD_TABLES)


def _later_rls_migrations() -> list[tuple[str, ...]]:
    """Tables put under RLS by later migrations (each exposes RLS_TABLES)."""
    out = []
    for path in sorted((Path(__file__).resolve().parents[1] / "migrations" / "versions").glob("2026*_00*.py")):
        if path.name <= "20261129_0009":
            continue
        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # type: ignore[union-attr]
        out.append(tuple(getattr(module, "RLS_TABLES", ())))
    return out


# ----------------------------------------------------------- PostgreSQL only
@pytest.fixture
def pg(is_postgres, database_url):
    if not is_postgres:
        pytest.skip("Row-level security exists on PostgreSQL only")
    engine = create_engine(database_url, poolclass=QueuePool, pool_size=1, max_overflow=0)
    yield engine
    engine.dispose()


@pytest.fixture
def two_tenants(make_user):
    a, b = make_user("RLS Tenant A"), make_user("RLS Tenant B")
    return a, a.create_shipment(), b, b.create_shipment()


def _count(conn, table: str, where: str = "", **params) -> int:
    return int(conn.execute(text(f"SELECT count(*) FROM {table} {where}"), params).scalar())


def test_runtime_role_is_least_privilege_and_rls_is_enforced(pg):
    report = runtime_role_report(pg)
    assert report is not None
    assert not report.superuser and not report.bypass_rls and not report.owns_tenant_tables
    assert report.rls_tables == report.rls_tables_expected
    assert report.enforced


def test_owner_role_bypasses_rls_which_is_why_the_app_must_not_use_it(pg):
    if not ADMIN_URL:
        pytest.skip("owner URL not provided by the runner")
    owner = create_engine(ADMIN_URL)
    try:
        report = runtime_role_report(owner)
        assert report is not None and not report.enforced
    finally:
        owner.dispose()


def test_missing_tenant_context_sees_and_writes_nothing(pg, two_tenants):
    a, shipment_a, _, _ = two_tenants
    with pg.connect() as conn:
        assert _count(conn, "shipments") == 0
        assert _count(conn, "shipment_events") == 0
        assert _count(conn, "addresses") == 0
        assert _count(conn, "route_plans") == 0
        assert conn.execute(text("UPDATE shipments SET reference = 'x' WHERE id = :id"),
                            {"id": shipment_a["id"]}).rowcount == 0
        assert conn.execute(text("DELETE FROM shipment_parcels WHERE shipment_id = :id"),
                            {"id": shipment_a["id"]}).rowcount == 0
    with pytest.raises(DBAPIError, match="row-level security"):
        with pg.begin() as conn:
            conn.execute(text("INSERT INTO depots (id, organization_id, name, line1, city, country_code, latitude, "
                              "longitude, active, created_at, updated_at) "
                              "VALUES (:id, :org, 'rls', 'x', 'x', 'GB', 1, 1, true, now(), now())"),
                         {"id": str(uuid.uuid4()), "org": a.org_id})


def test_wrong_tenant_context_cannot_read_update_or_insert_other_tenant_rows(pg, two_tenants):
    a, shipment_a, b, shipment_b = two_tenants
    with pg.begin() as conn:
        conn.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": b.org_id})
        assert _count(conn, "shipments", "WHERE id = :id", id=shipment_a["id"]) == 0
        assert _count(conn, "shipments", "WHERE id = :id", id=shipment_b["id"]) == 1
        assert _count(conn, "shipments", "WHERE organization_id = :o", o=a.org_id) == 0
        assert conn.execute(text("UPDATE shipments SET reference = 'pwned' WHERE id = :id"),
                            {"id": shipment_a["id"]}).rowcount == 0
    with pytest.raises(DBAPIError, match="row-level security"):
        with pg.begin() as conn:   # a row claiming tenant A written under tenant B's context
            conn.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": b.org_id})
            conn.execute(text("UPDATE shipments SET organization_id = :a WHERE id = :id"),
                         {"a": a.org_id, "id": shipment_b["id"]})


def test_tenant_context_is_transaction_scoped_and_cannot_leak_through_the_pool(pg, two_tenants):
    a, shipment_a, _, _ = two_tenants
    with pg.begin() as conn:                     # "request 1" on the only pooled connection
        conn.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": a.org_id})
        assert _count(conn, "shipments", "WHERE id = :id", id=shipment_a["id"]) == 1
        first_pid = conn.execute(text("SELECT pg_backend_pid()")).scalar()
    with pg.connect() as conn:                   # "request 2": same physical connection, no context
        assert conn.execute(text("SELECT pg_backend_pid()")).scalar() == first_pid
        assert conn.execute(text("SELECT current_setting('app.organization_id', true)")).scalar() in (None, "")
        assert _count(conn, "shipments") == 0
    with pytest.raises(RuntimeError):            # rollback also clears it
        with pg.begin() as conn:
            conn.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": a.org_id})
            raise RuntimeError("abort")
    with pg.connect() as conn:
        assert _count(conn, "shipments") == 0


def test_session_binding_survives_intermediate_commits(pg, two_tenants, app):
    a, shipment_a, _, _ = two_tenants
    sessions = tenant_sessionmaker(app.state.services.sessions, uuid.UUID(a.org_id))
    with sessions() as db:
        assert db.execute(text("SELECT count(*) FROM shipments WHERE id = :id"), {"id": shipment_a["id"]}).scalar() == 1
        db.commit()   # new transaction: the after_begin hook re-applies the tenant
        assert db.execute(text("SELECT count(*) FROM shipments WHERE id = :id"), {"id": shipment_a["id"]}).scalar() == 1


def test_child_tables_follow_their_parent_tenant(pg, make_user):
    a, b = make_user("RLS Planner A"), make_user("RLS Planner B")
    a.post("/api/v1/reset", {})
    assert a.post("/api/v1/optimise", {}).status_code == 200, "planner run needed for route rows"
    with pg.begin() as conn:
        conn.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": a.org_id})
        own = _count(conn, "route_stops")
    with pg.begin() as conn:
        conn.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": b.org_id})
        foreign = _count(conn, "route_stops r", "JOIN route_plans p ON p.id = r.route_plan_id "
                         "JOIN optimization_runs o ON o.id = p.optimization_run_id WHERE o.organization_id = :a",
                         a=a.org_id)
    assert own > 0 and foreign == 0


def test_security_definer_lookups_expose_only_identifiers(pg, two_tenants):
    a, shipment_a, _, _ = two_tenants
    with pg.connect() as conn:
        org = conn.execute(text("SELECT courier_tracking_organization(:n)"),
                           {"n": shipment_a["tracking_number"]}).scalar()
        assert str(org) == a.org_id
        assert conn.execute(text("SELECT courier_tracking_organization('MC00000000000X')")).scalar() is None
        assert _count(conn, "shipments") == 0     # the function did not widen visibility
        health = conn.execute(text("SELECT * FROM courier_job_health()")).mappings().one()
        assert set(health) == {"queued", "running", "stale_running", "dead_letter", "oldest_queued_seconds"}


def _complete_production_settings(monkeypatch, url):
    from app.core.settings import AppSettings, SmtpSettings
    for key, value in {"COURIER_WEBHOOK_SIGNING_KEY": "w" * 40, "COURIER_OBJECT_STORAGE_ENDPOINT": "https://s3.example.com",
                       "COURIER_OBJECT_STORAGE_BUCKET": "b", "COURIER_OBJECT_STORAGE_REGION": "r",
                       "COURIER_OBJECT_STORAGE_ACCESS_KEY_ID": "a", "COURIER_OBJECT_STORAGE_SECRET_ACCESS_KEY": "s"}.items():
        monkeypatch.setenv(key, value)
    return AppSettings(environment="production", database_url=url, auth_secret="x" * 48, auth_secret_ephemeral=False,
                       public_base_url="https://app.example.com", smtp=SmtpSettings(host="smtp.example.com", port=587),
                       object_storage="s3", rate_limit_backend="database")


def test_production_configuration_fails_closed(monkeypatch):
    from app.core.settings import AppSettings
    bare = AppSettings(environment="production", database_url="postgresql+psycopg://x@127.0.0.1/x")
    problems = " ".join(bare.production_problems())
    for needle in ("COURIER_AUTH_SECRET", "COURIER_PUBLIC_BASE_URL", "COURIER_WEBHOOK_SIGNING_KEY", "COURIER_SMTP_HOST",
                   "COURIER_OBJECT_STORAGE=s3"):
        assert needle in problems
    assert _complete_production_settings(monkeypatch, "postgresql+psycopg://x@127.0.0.1/x").production_problems() == []


def test_production_startup_refuses_a_role_that_bypasses_rls(monkeypatch):
    if not ADMIN_URL:
        pytest.skip("owner URL not provided by the runner")
    from starlette.testclient import TestClient
    from app.main import create_app
    app = create_app(settings=_complete_production_settings(monkeypatch, ADMIN_URL))
    with pytest.raises(RuntimeError, match="Row-level security is NOT enforced"):
        with TestClient(app):
            pass
    app.state.database_engine.dispose()
