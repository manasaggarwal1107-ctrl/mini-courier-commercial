"""Full-system audit: migration 0011 (planner tenant FKs) and the lossy-downgrade guards (0008, 0010).

All destructive experiments run in freshly created databases (PostgreSQL: a database created
next to the disposable test database through the owner URL; SQLite: a temp file).
"""
from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

ALEMBIC_INI = str(Path(__file__).resolve().parents[1] / "alembic.ini")


@contextmanager
def _fresh_pg():
    base = os.getenv("COURIER_TEST_ADMIN_DATABASE_URL") or os.getenv("COURIER_TEST_DATABASE_URL")
    if not base:
        pytest.skip("requires the disposable PostgreSQL test server")
    import psycopg
    from psycopg import sql
    url = make_url(base)
    assert url.host in {"127.0.0.1", "localhost"} and url.database.startswith("mini_courier_test_")
    name = f"{url.database}_m{uuid.uuid4().hex[:6]}"
    admin = dict(host=url.host, port=url.port, user=url.username, password=url.password, dbname=url.database, autocommit=True)
    with psycopg.connect(**admin) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield url.set(database=name).render_as_string(hide_password=False)
    finally:
        with psycopg.connect(**admin) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def _cfg(url, monkeypatch):
    monkeypatch.setenv("COURIER_DATABASE_URL", url)
    monkeypatch.setenv("APP_ENV", "test")
    return Config(ALEMBIC_INI)


def _orgs_and_locations(c):
    a, b, la, lb = (str(uuid.uuid4()) for _ in range(4))
    for org in (a, b):
        c.execute(text("INSERT INTO organizations (id, name, slug, status, timezone, settings) "
                       "VALUES (:o, 'M', :s, 'active', 'UTC', '{}')"), {"o": org, "s": f"m-{org[:8]}"})
    for loc, org, name in ((la, a, "A depot"), (lb, b, "B depot")):
        c.execute(text("INSERT INTO locations (id, organization_id, name, x, y, created_at, updated_at) "
                       "VALUES (:l, :o, :n, 1, 1, now(), now())"), {"l": loc, "o": org, "n": name})
    return a, b, la, lb


def _parcel(c, org, loc, code):
    c.execute(text("INSERT INTO parcels (record_id, organization_id, parcel_code, destination_name, destination_location_id, "
                   "weight_kg, priority, deadline, declared_value, status, created_at, updated_at) VALUES "
                   "(:r, :o, :p, 'x', :l, 1, 1, now(), 1, 'pending', now(), now())"),
              {"r": str(uuid.uuid4()), "o": org, "p": code, "l": loc})


def test_0011_refuses_existing_cross_tenant_references_without_changing_data(monkeypatch):
    with _fresh_pg() as url:
        cfg = _cfg(url, monkeypatch)
        command.upgrade(cfg, "20261129_0010")
        engine = create_engine(url)
        with engine.begin() as c:
            a, b, la, lb = _orgs_and_locations(c)
            _parcel(c, a, lb, "BAD-1")                                   # org A parcel -> org B location
        with pytest.raises(RuntimeError, match="Refusing to migrate"):
            command.upgrade(cfg, "20261129_0011")
        with engine.connect() as c:
            assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == "20261129_0010"
            assert c.execute(text("SELECT destination_location_id::text FROM parcels WHERE parcel_code='BAD-1'")).scalar() == lb
        engine.dispose()


def test_0011_enforces_tenant_fks_keeps_delete_semantics_and_downgrades(monkeypatch):
    with _fresh_pg() as url:
        cfg = _cfg(url, monkeypatch)
        command.upgrade(cfg, "head")
        engine = create_engine(url)
        with engine.begin() as c:
            a, b, la, lb = _orgs_and_locations(c)
            _parcel(c, a, la, "OK-1")
        with pytest.raises(IntegrityError):
            with engine.begin() as c:
                _parcel(c, a, lb, "BAD-2")                               # now refused by the database
        with engine.begin() as c:                                        # deleting a location clears only the link
            c.execute(text("DELETE FROM locations WHERE id = :l"), {"l": la})
            row = c.execute(text("SELECT organization_id::text, destination_location_id FROM parcels WHERE parcel_code='OK-1'")).one()
            assert row == (a, None)
            assert c.execute(text("SELECT courier_tracking_number_exists('MC0000000000000')")).scalar() is False
        command.downgrade(cfg, "20261129_0010")
        with engine.connect() as c:
            names = {r[0] for r in c.execute(text("SELECT conname FROM pg_constraint WHERE conname LIKE 'fk_%_org_%location'"))}
            assert names == set()
        command.upgrade(cfg, "head")
        engine.dispose()


def test_downgrade_guards_refuse_to_drop_commercial_and_financial_records(monkeypatch):
    with _fresh_pg() as url:
        cfg = _cfg(url, monkeypatch)
        command.upgrade(cfg, "head")
        engine = create_engine(url)
        with engine.begin() as c:
            org = str(uuid.uuid4())
            c.execute(text("INSERT INTO organizations (id, name, slug, status, timezone, settings) "
                           "VALUES (:o, 'G', :s, 'active', 'UTC', '{}')"), {"o": org, "s": f"g-{org[:8]}"})
            c.execute(text("INSERT INTO usage_records (id, organization_id, metric, kind, dedupe_key, quantity, occurred_on) "
                           "VALUES (:i, :o, 'shipments', 'event', 'k', 1, now())"), {"i": str(uuid.uuid4()), "o": org})
        with pytest.raises(RuntimeError, match="Refusing to downgrade.*usage_records"):
            command.downgrade(cfg, "20261129_0009")
        with engine.connect() as c:
            assert c.execute(text("SELECT count(*) FROM usage_records")).scalar() == 1
            # the whole multi-step downgrade rolled back atomically: still at head, not half-way
            assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == "20261129_0011"
        with engine.begin() as c:
            c.execute(text("DELETE FROM usage_records"))
        command.downgrade(cfg, "20261129_0009")                         # empty tables: allowed
        command.upgrade(cfg, "head")
        engine.dispose()


def test_sqlite_chain_through_0011_is_a_clean_no_op(tmp_path, monkeypatch):
    url = f"sqlite+pysqlite:///{tmp_path / 'final.sqlite3'}"
    cfg = _cfg(url, monkeypatch)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "20261129_0010")
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    with engine.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == "20261129_0011"
    engine.dispose()
