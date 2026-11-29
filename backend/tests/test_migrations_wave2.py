"""Wave 2 migrations (0005-0008): Wave 1 data preserved, reversible, lossy downgrade refused."""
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
WAVE2_TABLES = {"depots", "dispatch_route_plans", "dispatch_route_plan_routes", "dispatch_route_plan_stops",
                "dispatch_stops", "dispatch_events", "delivery_proofs", "stored_objects", "operational_exceptions",
                "idempotency_records", "rate_limit_buckets", "customers", "customer_accounts", "customer_invitations",
                "background_jobs", "tax_rates", "tax_rate_components", "pricing_zones", "pricing_zone_rules",
                "rate_cards", "shipment_charges", "document_sequences", "invoices", "invoice_lines",
                "invoice_line_taxes", "credit_notes", "payments", "payment_allocations", "refunds"}


def _seed_wave1(url: str) -> dict[str, str]:
    sqlite = url.startswith("sqlite")
    uid = (lambda: uuid.uuid4().hex) if sqlite else (lambda: str(uuid.uuid4()))
    ids = {k: uid() for k in ("org", "sender", "recipient", "shipment", "vehicle")}
    engine = create_engine(url)
    with engine.begin() as c:
        c.execute(text("INSERT INTO organizations (id, name, slug, status, timezone, settings) "
                       "VALUES (:org, 'Wave1 Org', :slug, 'active', 'UTC', '{}')"),
                  {"org": ids["org"], "slug": f"wave1-{uuid.uuid4().hex[:6]}"})
        for key in ("sender", "recipient"):
            c.execute(text("INSERT INTO addresses (id, organization_id, contact_name, line1, city, country_code) "
                           "VALUES (:i, :o, 'Person', '1 Road', 'Delhi', 'IN')"), {"i": ids[key], "o": ids["org"]})
        c.execute(text("INSERT INTO shipments (id, organization_id, tracking_number, sender_address_id, "
                       "recipient_address_id, service_type, priority, status, currency, version) VALUES "
                       "(:i, :o, 'MC0000000000W1', :s, :r, 'standard', 'normal', 'created', 'INR', 1)"),
                  {"i": ids["shipment"], "o": ids["org"], "s": ids["sender"], "r": ids["recipient"]})
        c.execute(text("INSERT INTO vehicles (id, organization_id, registration_number, vehicle_type, capacity_value, "
                       "capacity_unit, status, availability, version) VALUES "
                       "(:i, :o, 'DL 1 AB 1', 'van', 500, 'kg', 'active', 'available', 1)"),
                  {"i": ids["vehicle"], "o": ids["org"]})
    engine.dispose()
    return ids


def _exercise(url: str, monkeypatch) -> None:
    monkeypatch.setenv("COURIER_DATABASE_URL", url)
    monkeypatch.setenv("APP_ENV", "test")
    cfg = Config(ALEMBIC_INI)
    command.upgrade(cfg, "20261127_0004")
    ids = _seed_wave1(url)
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    try:
        with engine.connect() as c:
            assert WAVE2_TABLES <= set(inspect(c).get_table_names())
            row = c.execute(text("SELECT status, origin, customer_id, delivery_window_end FROM shipments")).one()
            assert tuple(row) == ("created", "staff", None, None)            # Wave 1 row preserved + defaults
            assert c.execute(text("SELECT registration_number, average_speed_kmh FROM vehicles")).one() == ("DL 1 AB 1", None)
        with engine.begin() as c:   # a Wave 2-only status makes a downgrade below 0007 lossy
            c.execute(text("UPDATE shipments SET status = 'requested'"))
    finally:
        engine.dispose()
    with pytest.raises(RuntimeError, match="requested"):
        command.downgrade(cfg, "20261128_0006")
    engine = create_engine(url)
    with engine.begin() as c:
        c.execute(text("UPDATE shipments SET status = 'created'"))
    engine.dispose()
    command.downgrade(cfg, "20261127_0004")
    engine = create_engine(url)
    try:
        with engine.connect() as c:
            tables = set(inspect(c).get_table_names())
            assert not (WAVE2_TABLES & tables)
            cols = {col["name"] for col in inspect(c).get_columns("shipments")}
            assert "customer_id" not in cols and "pickup_window_start" not in cols
            assert c.execute(text("SELECT tracking_number FROM shipments")).scalar() == "MC0000000000W1"
            assert c.execute(text("SELECT count(*) FROM vehicles")).scalar() == 1
    finally:
        engine.dispose()
    command.upgrade(cfg, "head")   # and forward again


def test_wave2_migrations_on_sqlite(tmp_path, monkeypatch):
    _exercise(f"sqlite+pysqlite:///{tmp_path / 'wave2-migrations.sqlite3'}", monkeypatch)


def test_wave2_migrations_on_postgresql(monkeypatch):
    # Creating databases needs the owner role (the app runtime role is least-privilege).
    base = os.getenv("COURIER_TEST_ADMIN_DATABASE_URL") or os.getenv("COURIER_TEST_DATABASE_URL")
    if not base:
        pytest.skip("requires the disposable PostgreSQL test server")
    import psycopg
    from psycopg import sql
    url = make_url(base)
    assert url.host in {"127.0.0.1", "localhost"} and url.database.startswith("mini_courier_test_")
    name = f"{url.database}_w2"
    admin = dict(host=url.host, port=url.port, user=url.username, password=url.password, dbname=url.database,
                 autocommit=True)
    with psycopg.connect(**admin) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        _exercise(url.set(database=name).render_as_string(hide_password=False), monkeypatch)
    finally:
        with psycopg.connect(**admin) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
