"""Explicit, append-only import of a legacy planner JSON export into ONE organization of local PostgreSQL.

The target organization must be named explicitly with --organization <slug>; records are
never attached to an organization implicitly.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.settings import AppSettings  # noqa: E402
from app.db.engine import build_engine, build_session_factory, verify_database  # noqa: E402
from app.errors import ApiError  # noqa: E402
from app.models import Location, Parcel, ParcelDraft, Road, Settings  # noqa: E402
from app.repositories.planning import PlanningRepository  # noqa: E402
from app.services.planner import PlannerService  # noqa: E402


def parse_source(path: Path) -> dict[str, Any]:
    if path.stat().st_size > 50 * 1024 * 1024:
        raise ValueError("Source file exceeds the 50 MB import limit")
    parsed = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(parsed, list):
        data = {"parcels": parsed}
    elif isinstance(parsed, dict):
        data = parsed
    else:
        raise ValueError("Source JSON must be a planner state object or a parcel array")
    if not isinstance(data.get("parcels"), list):
        raise ValueError("Source must contain a parcels array")
    graph = data.get("graph")
    if graph is None and ("locations" in data or "roads" in data):
        graph = {"locations": data.get("locations", []), "roads": data.get("roads", [])}
    if graph is None:
        graph = {}
    if not isinstance(graph, dict):
        raise ValueError("graph must be an object")
    locations, roads = graph.get("locations", []), graph.get("roads", [])
    if not isinstance(locations, list) or not isinstance(roads, list):
        raise ValueError("graph locations and roads must be arrays")
    if sum(map(len, (data["parcels"], locations, roads))) > 100_000:
        raise ValueError("Source contains more than 100,000 records")
    data["graph"] = {"locations": locations, "roads": roads}
    return data


def import_file(path: Path, organization_slug: str | None = None) -> int:
    settings = AppSettings.from_env()
    if settings.environment != "development" or not settings.database_url:
        raise RuntimeError("Set APP_ENV=development and COURIER_DATABASE_URL for a local development database")
    url = make_url(settings.database_url)
    database_name = (url.database or "").lower()
    forbidden_name = any(tag in database_name for tag in ("prod", "academic", "capstone"))
    if (url.drivername != "postgresql+psycopg" or url.host not in {"localhost", "127.0.0.1", "::1"}
            or not any(tag in database_name for tag in ("dev", "test")) or forbidden_name):
        raise RuntimeError("Refusing import: target must be a localhost PostgreSQL database with 'dev' or 'test' in its name")

    data = parse_source(path)
    engine = build_engine(settings.database_url, settings.environment)
    try:
        verify_database(engine)
        if not organization_slug:
            raise RuntimeError("--organization <slug> is required; imports are always tenant-scoped")
        from sqlalchemy import select
        from app.db.identity import Organization
        sessions = build_session_factory(engine)
        with sessions() as session:
            org = session.scalar(select(Organization).where(Organization.slug == organization_slug))
        if org is None or org.status != "active":
            raise RuntimeError(f"No active organization with slug '{organization_slug}'")
        planner = PlannerService(PlanningRepository(sessions, org.id))
        counts = {"discovered": 0, "inserted": 0, "skipped": 0, "rejected": 0}
        errors: list[str] = []

        existing_locations = set(planner.location_names())
        for index, item in enumerate(data["graph"]["locations"], start=1):
            counts["discovered"] += 1
            try:
                model = Location.model_validate(item)
                if model.name in existing_locations:
                    counts["skipped"] += 1
                    continue
                planner.add_location(model)
                existing_locations.add(model.name)
                counts["inserted"] += 1
            except Exception as exc:
                counts["rejected"] += 1
                errors.append(f"location[{index}]: {exc}")

        existing_roads = {frozenset((r["a"], r["b"])) for r in planner.graph_data()["roads"]}
        for index, item in enumerate(data["graph"]["roads"], start=1):
            counts["discovered"] += 1
            try:
                model = Road.model_validate(item)
                key = frozenset((model.a, model.b))
                if key in existing_roads:
                    counts["skipped"] += 1
                    continue
                planner.add_road(model)
                existing_roads.add(key)
                counts["inserted"] += 1
            except Exception as exc:
                counts["rejected"] += 1
                errors.append(f"road[{index}]: {exc}")

        existing_parcels = {row["id"] for row in planner.parcels()}
        for index, item in enumerate(data["parcels"], start=1):
            counts["discovered"] += 1
            try:
                parcel = Parcel.model_validate(item)
                if parcel.id in existing_parcels:
                    counts["skipped"] += 1
                    continue
                planner.add_parcel(ParcelDraft.model_validate(parcel.model_dump()))
                existing_parcels.add(parcel.id)
                counts["inserted"] += 1
            except Exception as exc:
                counts["rejected"] += 1
                errors.append(f"parcel[{index}]: {exc}")

        if isinstance(data.get("settings"), dict):
            counts["discovered"] += 1
            try:
                Settings.model_validate(data["settings"])
                if planner.has_settings_record():
                    counts["skipped"] += 1
                else:
                    planner.update_settings(data["settings"])
                    counts["inserted"] += 1
            except Exception as exc:
                counts["rejected"] += 1
                errors.append(f"settings: {exc}")

        print(json.dumps({**counts, "errors": errors}, indent=2))
        return 2 if counts["rejected"] else 0
    finally:
        engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="Explicit legacy JSON state or parcel array")
    parser.add_argument("--organization", required=True, help="Slug of the active target organization")
    args = parser.parse_args()
    try:
        return import_file(args.source.expanduser().resolve(strict=True), args.organization)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Import not performed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
