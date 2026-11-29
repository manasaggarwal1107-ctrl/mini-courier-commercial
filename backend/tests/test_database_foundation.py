"""Isolated SQLAlchemy/repository/lifecycle tests; SQLite is not PostgreSQL integration evidence."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from starlette.testclient import TestClient

from app.core.settings import AppSettings
from app.db.base import Base
from app.db.engine import build_engine, build_session_factory, transaction
from app.db.identity import Organization
from app.db.models import (LocationRecord, OptimizationRun, ParcelRecord,
                           RoutePlan, RouteStop, RouteStopParcel)
from app.errors import ApiError
from app.models import Location, ParcelDraft, Road, Settings
from app.repositories.planning import PlanningRepository
from app.services.planner import PlannerService


@pytest.fixture
def planner(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'planner-test.sqlite3'}"
    engine = build_engine(url, "test")
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)
    org_id = uuid.uuid4()
    with factory.begin() as session:
        session.add(Organization(id=org_id, name="Repository Test Org", slug=f"repo-{org_id.hex[:8]}", settings={}))
    yield PlannerService(PlanningRepository(factory, org_id)), engine, factory
    engine.dispose()


def seed_network(planner: PlannerService) -> None:
    planner.add_location(Location(name="Depot", x=0, y=0))
    planner.add_location(Location(name="A", x=10, y=10))
    planner.add_road(Road(a="Depot", b="A", weight=3.25, bidirectional=True))


def test_repository_parcel_relations_and_config(planner):
    service, _engine, _factory = planner
    seed_network(service)
    created = service.add_parcel(ParcelDraft(destination="A", weight=4, priority=3,
        deadline="2026-12-03T17:30", value=125, id="PKG-X"))
    assert created["id"] == "PKG-X"
    assert service.parcels()[0]["value"] == 125
    assert service.update_settings(Settings(capacity=50, depot="Depot", dispatch_time="2026-12-01T09:00",
        speed_kmph=30, service_minutes=5).model_dump()) == {
            "capacity": 50, "depot": "Depot", "dispatch_time": "2026-12-01T09:00",
            "speed_kmph": 30.0, "service_minutes": 5}
    service.update_parcel("PKG-X", ParcelDraft(id="PKG-X", destination="A", weight=5,
        priority=2, deadline="2026-12-04", value=99))
    assert service.parcels()[0]["weight"] == 5
    service.delete_parcel("PKG-X")
    assert service.parcels() == []


def test_repository_validation_and_referential_constraints(planner):
    service, _engine, factory = planner
    with pytest.raises(ApiError, match="not a location"):
        service.add_parcel(ParcelDraft(destination="Unknown", weight=1, priority=1,
            deadline="2026-12-03", value=0))
    seed_network(service)
    with pytest.raises(ApiError, match="already exists"):
        service.add_location(Location(name="A", x=20, y=20))
    with pytest.raises(ApiError, match="cannot be removed"):
        service.remove_location("Depot")
    with factory.begin() as session:
        session.add(ParcelRecord(organization_id=uuid.uuid4(), parcel_code="BAD", destination_name="missing", weight_kg=0,
            priority=8, deadline=__import__("datetime").datetime(2026, 12, 1), declared_value=-1,
            status="pending"))
        with pytest.raises(IntegrityError):
            session.flush()


def test_transaction_context_rolls_back(planner):
    _service, _engine, factory = planner
    with pytest.raises(RuntimeError):
        with transaction(factory) as session:
            session.add(LocationRecord(organization_id=uuid.uuid4(), name="temporary", x=0, y=0))
            raise RuntimeError("exercise rollback")
    with factory() as session:
        assert session.scalar(select(LocationRecord).where(LocationRecord.name == "temporary")) is None


def test_optimization_persists_normalized_route_and_stop_assignments(planner):
    from app.services.pipeline import run_pipeline
    service, _engine, factory = planner
    seed_network(service)
    service.add_parcel(ParcelDraft(destination="A", weight=4, priority=3,
        deadline="2026-12-03T17:30", value=125, id="PKG-ROUTE"))
    result = run_pipeline(service.parcels(), service.graph_data(), service.settings())
    service.set_result("last_result", result)
    assert service.get_result("last_result")["selected"][0]["id"] == "PKG-ROUTE"
    with factory() as session:
        assert session.scalar(select(OptimizationRun)) is not None
        assert session.scalar(select(RoutePlan)) is not None
        stop = session.scalar(select(RouteStop))
        assert stop.location_name == "A"
        assignment = session.scalar(select(RouteStopParcel))
        assert assignment.parcel_code == "PKG-ROUTE"
        assert assignment.parcel_record_id is not None


def test_database_state_and_versioned_api_are_backed_by_relations(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'api.sqlite3'}"
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    import os
    old_url, old_env = os.environ.get("COURIER_DATABASE_URL"), os.environ.get("APP_ENV")
    os.environ["COURIER_DATABASE_URL"], os.environ["APP_ENV"] = url, "test"
    try:
        command.upgrade(config, "head")
    finally:
        if old_url is None: os.environ.pop("COURIER_DATABASE_URL", None)
        else: os.environ["COURIER_DATABASE_URL"] = old_url
        if old_env is None: os.environ.pop("APP_ENV", None)
        else: os.environ["APP_ENV"] = old_env
    from app.main import create_app
    app = create_app(settings=AppSettings(environment="test", database_url=url))
    with TestClient(app) as client:
        assert client.get("/api/v1/health/live").json() == {"status": "live"}
        assert client.get("/api/v1/health/ready").json() == {"status": "ready", "database": "available"}
        assert client.get("/api/v1/state").status_code == 401  # planner data is never anonymous
        me = client.post("/api/v1/auth/register", json={"email": "phase02@example.com", "full_name": "P",
                                                         "password": "correct horse battery 9",
                                                         "organization_name": "Phase Two"}).json()
        client.headers.update({"X-Organization-Id": me["memberships"][0]["organization"]["id"],
                               "X-CSRF-Token": client.cookies.get("mc_csrf")})
        state = client.get("/api/v1/state")
        assert state.status_code == 200
        assert state.json()["parcels"] == []
        assert state.json()["graph"] == {"locations": [], "roads": []}
        created = client.post("/api/v1/graph/locations", json={"name": "Depot", "x": 1, "y": 2})
        assert created.status_code == 201
        assert client.get("/api/graph").json()["locations"][0]["name"] == "Depot"
        parcel = client.post("/api/v1/parcels", json={"destination": "Depot", "weight": 2,
            "priority": 1, "deadline": "2026-12-05", "value": 15})
        assert parcel.status_code == 201
        page = client.get("/api/v1/parcels/page?limit=1&offset=0&status=pending").json()
        assert page["pagination"] == {"limit": 1, "offset": 0, "total": 1}
        assert page["parcels"][0]["id"] == parcel.json()["id"]


def test_application_does_not_create_schema_automatically(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'empty.sqlite3'}"
    from app.main import create_app
    app = create_app(settings=AppSettings(environment="test", database_url=url))
    engine = app.state.database_engine
    with pytest.raises(RuntimeError, match="connectivity/schema check failed"):
        with TestClient(app):
            pass
    assert inspect(engine).get_table_names() == []
    engine.dispose()


def test_application_fails_explicitly_without_database_url():
    from app.main import create_app
    app = create_app(settings=AppSettings(environment="development", database_url=None))
    with pytest.raises(RuntimeError, match="COURIER_DATABASE_URL is required"):
        with TestClient(app):
            pass


def test_alembic_migration_upgrade_and_downgrade_on_disposable_sqlite(tmp_path, monkeypatch):
    url = f"sqlite+pysqlite:///{tmp_path / 'migration.sqlite3'}"
    monkeypatch.setenv("COURIER_DATABASE_URL", url)
    monkeypatch.setenv("APP_ENV", "test")
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "head")
    engine = create_engine(url)
    try:
        tables = set(inspect(engine).get_table_names())
        assert {"locations", "roads", "parcels", "planner_settings", "optimization_runs",
                "route_plans", "route_stops", "route_stop_parcels", "benchmark_runs", "alembic_version"} <= tables
        with Session(engine) as session:
            assert session.scalar(select(OptimizationRun)) is None
    finally:
        engine.dispose()
    command.downgrade(config, "base")
    engine = create_engine(url)
    try:
        assert inspect(engine).get_table_names() == ["alembic_version"]
    finally:
        engine.dispose()


def test_legacy_import_parser_accepts_explicit_parcel_array(tmp_path):
    from scripts.import_planner_json import parse_source
    path = tmp_path / "legacy-parcels.json"
    path.write_text(json.dumps([{"id": "P-1"}]), encoding="utf-8")
    assert parse_source(path) == {"parcels": [{"id": "P-1"}], "graph": {"locations": [], "roads": []}}


def test_legacy_import_rejects_nonlocal_database_before_connect(monkeypatch, tmp_path):
    from scripts.import_planner_json import import_file
    source = tmp_path / "valid.json"
    source.write_text("[]", encoding="utf-8")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("COURIER_DATABASE_URL", "postgresql+psycopg://user:placeholder@remote.example:5432/mini_courier_dev")
    with pytest.raises(RuntimeError, match="target must be a localhost"):
        import_file(source)
