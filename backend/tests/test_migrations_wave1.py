"""Wave 1 migration safety: legacy data preservation, quarantine, reversibility, refusal of lossy downgrades."""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

ALEMBIC_INI = str(Path(__file__).resolve().parents[1] / "alembic.ini")
WAVE1_TABLES = {"organizations", "users", "organization_memberships", "organization_invitations", "auth_sessions",
                "auth_refresh_tokens", "auth_action_tokens", "audit_events", "addresses", "shipments",
                "shipment_parcels", "shipment_events", "couriers", "vehicles", "dispatches", "dispatch_assignments"}


def _seed_phase02(url: str) -> None:
    engine = create_engine(url)
    with engine.begin() as c:
        a, b = uuid.uuid4(), uuid.uuid4()
        uid = (lambda u: u.hex) if url.startswith("sqlite") else str
        c.execute(text("INSERT INTO locations (id, name, x, y) VALUES (:a, 'Depot', 1, 1), (:b, 'Market', 2, 2)"),
                  {"a": uid(a), "b": uid(b)})
        c.execute(text("INSERT INTO roads (id, location_a_id, location_b_id, weight, bidirectional) "
                       "VALUES (:i, :a, :b, 3, true)"), {"i": uid(uuid.uuid4()), "a": uid(a), "b": uid(b)})
        c.execute(text("INSERT INTO parcels (record_id, parcel_code, destination_name, destination_location_id, "
                       "weight_kg, priority, deadline, declared_value, status) VALUES "
                       "(:i, 'PKG-0001', 'Market', :b, 3, 2, '2026-12-01 10:00:00', 50, 'pending')"),
                  {"i": uid(uuid.uuid4()), "b": uid(b)})
        c.execute(text("INSERT INTO planner_settings (singleton_key, depot_name, capacity_kg) VALUES ('default', 'Depot', 77)"))
    engine.dispose()


def _exercise(url: str, monkeypatch) -> None:
    monkeypatch.setenv("COURIER_DATABASE_URL", url)
    monkeypatch.setenv("APP_ENV", "test")
    cfg = Config(ALEMBIC_INI)
    command.upgrade(cfg, "20261127_0001")
    _seed_phase02(url)
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    try:
        with engine.connect() as c:
            assert WAVE1_TABLES <= set(inspect(c).get_table_names())
            orgs = c.execute(text("SELECT id, status FROM organizations")).all()
            assert len(orgs) == 1 and orgs[0].status == "legacy_quarantine"
            assert c.execute(text("SELECT count(*) FROM organization_memberships")).scalar() == 0
            for table in ("locations", "roads", "parcels", "planner_settings"):
                owners = c.execute(text(f"SELECT DISTINCT organization_id FROM {table}")).scalars().all()
                assert len(owners) == 1 and str(owners[0]).replace("-", "") == str(orgs[0].id).replace("-", "")
            assert c.execute(text("SELECT capacity_kg FROM planner_settings")).scalar() == 77
            assert c.execute(text("SELECT count(*) FROM parcels")).scalar() == 1
    finally:
        engine.dispose()
    command.downgrade(cfg, "20261127_0001")
    engine = create_engine(url)
    try:
        with engine.connect() as c:
            tables = set(inspect(c).get_table_names())
            assert not (WAVE1_TABLES & tables)
            assert c.execute(text("SELECT count(*) FROM locations")).scalar() == 2
            assert c.execute(text("SELECT count(*) FROM roads")).scalar() == 1
            assert c.execute(text("SELECT parcel_code FROM parcels")).scalar() == "PKG-0001"
            assert c.execute(text("SELECT singleton_key, capacity_kg FROM planner_settings")).one() == ("default", 77)
    finally:
        engine.dispose()
    # Re-upgrade, add planning data for a second organization, and confirm a lossy downgrade is refused.
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    try:
        with engine.begin() as c:
            org = uuid.uuid4()
            uid = org.hex if url.startswith("sqlite") else str(org)
            c.execute(text("INSERT INTO organizations (id, name, slug, status, timezone, settings) "
                           "VALUES (:i, 'Second', :s, 'active', 'UTC', '{}')"), {"i": uid, "s": f"second-{org.hex[:6]}"})
            c.execute(text("INSERT INTO locations (id, organization_id, name, x, y) VALUES (:i, :o, 'Depot', 5, 5)"),
                      {"i": uuid.uuid4().hex if url.startswith("sqlite") else str(uuid.uuid4()), "o": uid})
    finally:
        engine.dispose()
    with pytest.raises(RuntimeError, match="more than one organization"):
        command.downgrade(cfg, "20261127_0001")


def test_wave1_migrations_on_sqlite(tmp_path, monkeypatch):
    _exercise(f"sqlite+pysqlite:///{tmp_path / 'wave1-migrations.sqlite3'}", monkeypatch)


def test_wave1_migrations_on_postgresql(monkeypatch):
    # Creating databases needs the owner role (the app runtime role is least-privilege).
    base = os.getenv("COURIER_TEST_ADMIN_DATABASE_URL") or os.getenv("COURIER_TEST_DATABASE_URL")
    if not base:
        pytest.skip("requires the disposable PostgreSQL test server")
    import psycopg
    from psycopg import sql
    url = make_url(base)
    assert url.host in {"127.0.0.1", "localhost"} and url.database.startswith("mini_courier_test_")
    name = f"{url.database}_mig"
    admin = dict(host=url.host, port=url.port, user=url.username, password=url.password, dbname=url.database,
                 autocommit=True)
    with psycopg.connect(**admin) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        _exercise(url.set(database=name).render_as_string(hide_password=False), monkeypatch)
    finally:
        with psycopg.connect(**admin) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def test_legacy_workspace_claim_and_platform_admin_cli(tmp_path, monkeypatch):
    """Quarantined Phase 02 data becomes reachable only after an explicit operator claim."""
    import sys
    from scripts import platform_admin
    url = f"sqlite+pysqlite:///{tmp_path / 'claim.sqlite3'}"
    monkeypatch.setenv("COURIER_DATABASE_URL", url)
    monkeypatch.setenv("APP_ENV", "test")
    cfg = Config(ALEMBIC_INI)
    command.upgrade(cfg, "20261127_0001")
    _seed_phase02(url)
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    with engine.begin() as c:
        c.execute(text("INSERT INTO users (id, email, full_name, status, is_platform_admin) "
                       "VALUES (:i, 'owner@example.com', 'Owner', 'active', false)"), {"i": uuid.uuid4().hex})
    for argv, expected in ((["claim-legacy", "--owner-email", "nobody@example.com", "--name", "X"], "existing active user"),):
        monkeypatch.setattr(sys, "argv", ["platform_admin.py", *argv])
        with pytest.raises(SystemExit, match=expected):
            platform_admin.main()
    monkeypatch.setattr(sys, "argv", ["platform_admin.py", "claim-legacy", "--owner-email", "owner@example.com",
                                      "--name", "Recovered Couriers", "--slug", "recovered"])
    assert platform_admin.main() == 0
    monkeypatch.setattr(sys, "argv", ["platform_admin.py", "grant-admin", "--email", "owner@example.com"])
    assert platform_admin.main() == 0
    with engine.connect() as c:
        org = c.execute(text("SELECT name, slug, status FROM organizations")).one()
        assert tuple(org) == ("Recovered Couriers", "recovered", "active")
        assert c.execute(text("SELECT role FROM organization_memberships")).scalar() == "owner"
        assert c.execute(text("SELECT is_platform_admin FROM users")).scalar() in (1, True)
        assert c.execute(text("SELECT count(*) FROM parcels")).scalar() == 1
    engine.dispose()
    # A second claim is refused because no quarantined organization remains.
    monkeypatch.setattr(sys, "argv", ["platform_admin.py", "claim-legacy", "--owner-email", "owner@example.com", "--name", "Y"])
    with pytest.raises(SystemExit, match="exactly one"):
        platform_admin.main()
