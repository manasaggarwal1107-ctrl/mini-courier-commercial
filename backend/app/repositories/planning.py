"""SQLAlchemy repository for the planner's relational state."""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from typing import Any, Iterator, Optional

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload, sessionmaker

from ..algorithms.graph import Graph
from ..config import DEFAULT_SETTINGS
from ..errors import ApiError
from ..db.tenancy import tenant_sessionmaker
from ..models import Location, Parcel, ParcelDraft, Road
from ..db.models import (BenchmarkRun, LocationRecord, OptimizationRun,
                         ParcelRecord, PlannerSettingsRecord, RoadRecord,
                         RoutePlan, RouteStop, RouteStopParcel)


class PlanningRepository:
    """Owns SQL queries and persistence transactions; sessions are never shared.

    Every instance is bound to exactly one organization (resolved server-side
    from the caller's membership) and every query below is filtered by it.
    """

    def __init__(self, sessions: sessionmaker[Session], organization_id: uuid.UUID) -> None:
        if organization_id is None:
            raise RuntimeError("PlanningRepository requires an organization id")
        # Every session of this repository carries the tenant into PostgreSQL RLS.
        self._sessions = tenant_sessionmaker(sessions, organization_id)
        self._org = organization_id

    @contextmanager
    def _planning_read_transaction(self) -> Iterator[Session]:
        """Hold a repeatable-read PostgreSQL snapshot for optimization inputs."""
        with self._sessions() as session:
            with session.begin():
                if session.get_bind().dialect.name == "postgresql":
                    session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                yield session

    @staticmethod
    def _parcel_dict(row: ParcelRecord) -> dict[str, Any]:
        return {"id": row.parcel_code, "destination": row.destination_name,
                "weight": row.weight_kg, "priority": row.priority,
                "deadline": row.deadline.strftime("%Y-%m-%dT%H:%M"),
                "value": row.declared_value, "status": row.status}

    @staticmethod
    def _settings_dict(row: PlannerSettingsRecord | None) -> dict[str, Any]:
        if row is None:
            return dict(DEFAULT_SETTINGS)
        return {"capacity": row.capacity_kg, "depot": row.depot_name,
                "dispatch_time": row.dispatch_time.strftime("%Y-%m-%dT%H:%M"),
                "speed_kmph": float(row.speed_kmph), "service_minutes": row.service_minutes}

    def _locations(self, session: Session) -> list[LocationRecord]:
        return list(session.scalars(select(LocationRecord).where(LocationRecord.organization_id == self._org)
                                    .order_by(LocationRecord.name)))

    def _parcel_rows(self, session: Session) -> list[ParcelRecord]:
        rows = session.scalars(select(ParcelRecord).where(ParcelRecord.organization_id == self._org)
                               .order_by(ParcelRecord.created_at, ParcelRecord.record_id).limit(10_001)).all()
        if len(rows) > 10_000:
            raise ApiError(413, "resource_limit", "Planner supports at most 10,000 parcels per workspace; pagination is required before exceeding this limit")
        return list(rows)

    def _settings_row(self, session: Session) -> PlannerSettingsRecord | None:
        return session.get(PlannerSettingsRecord, self._org)

    def _location_by_name(self, session: Session, name: str) -> LocationRecord | None:
        return session.scalar(select(LocationRecord).where(LocationRecord.organization_id == self._org,
                                                           LocationRecord.name == name))

    def _parcel_by_code(self, session: Session, code: str) -> ParcelRecord | None:
        return session.scalar(select(ParcelRecord).where(ParcelRecord.organization_id == self._org,
                                                         ParcelRecord.parcel_code == code))

    def _roads(self, session: Session) -> list[dict[str, Any]]:
        # Use an explicit alias for the second endpoint.
        from sqlalchemy.orm import aliased
        b_location = aliased(LocationRecord)
        rows = session.execute(select(RoadRecord, LocationRecord.name, b_location.name)
            .join(LocationRecord, RoadRecord.location_a_id == LocationRecord.id)
            .join(b_location, RoadRecord.location_b_id == b_location.id)
            .where(RoadRecord.organization_id == self._org)
            .order_by(RoadRecord.id)).all()
        return [{"a": a, "b": b, "weight": float(road.weight), "bidirectional": road.bidirectional}
                for road, a, b in rows]

    def parcels(self) -> list[dict[str, Any]]:
        with self._sessions() as session:
            return [self._parcel_dict(row) for row in self._parcel_rows(session)]

    def list_parcels_page(self, *, limit: int, offset: int, status: str | None = None) -> tuple[list[dict[str, Any]], int]:
        with self._sessions() as session:
            criteria = [ParcelRecord.organization_id == self._org]
            if status:
                criteria.append(ParcelRecord.status == status)
            total = session.scalar(select(func.count()).select_from(ParcelRecord).where(*criteria)) or 0
            statement = select(ParcelRecord).where(*criteria).order_by(
                ParcelRecord.created_at, ParcelRecord.record_id).offset(offset).limit(limit)
            rows = session.scalars(statement).all()
            return [self._parcel_dict(row) for row in rows], int(total)

    def location_names(self) -> set[str]:
        with self._sessions() as session:
            return set(session.scalars(select(LocationRecord.name).where(LocationRecord.organization_id == self._org)))

    def graph_data(self) -> dict[str, Any]:
        with self._sessions() as session:
            locations = self._locations(session)
            return {"locations": [{"name": row.name, "x": float(row.x), "y": float(row.y)} for row in locations],
                    "roads": self._roads(session)}

    def graph(self) -> Graph:
        data = self.graph_data()
        graph = Graph()
        for location in data["locations"]:
            graph.add_node(location["name"])
        for road in data["roads"]:
            graph.add_edge(road["a"], road["b"], road["weight"], road["bidirectional"])
        return graph

    def settings(self) -> dict[str, Any]:
        with self._sessions() as session:
            return self._settings_dict(self._settings_row(session))

    def has_settings_record(self) -> bool:
        with self._sessions() as session:
            return self._settings_row(session) is not None

    @property
    def state(self) -> dict[str, Any]:
        with self._sessions() as session:
            parcels = self._parcel_rows(session)
            locations = self._locations(session)
            settings_row = self._settings_row(session)
            latest = session.scalar(select(OptimizationRun.result_data).where(
                OptimizationRun.organization_id == self._org, OptimizationRun.is_current.is_(True))
                .order_by(OptimizationRun.created_at.desc()).limit(1))
            benchmark = session.scalar(select(BenchmarkRun.result_data).where(
                BenchmarkRun.organization_id == self._org, BenchmarkRun.is_current.is_(True))
                .order_by(BenchmarkRun.created_at.desc()).limit(1))
            return {"parcels": [self._parcel_dict(row) for row in parcels],
                    "graph": {"locations": [{"name": row.name, "x": float(row.x), "y": float(row.y)} for row in locations],
                              "roads": self._roads(session)},
                    "settings": self._settings_dict(settings_row), "last_result": latest, "last_benchmark": benchmark}

    def planning_snapshot(self) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        """Read parcel, network and settings inputs consistently in one transaction."""
        with self._planning_read_transaction() as session:
            parcels = self._parcel_rows(session)
            locations = self._locations(session)
            graph = {"locations": [{"name": row.name, "x": float(row.x), "y": float(row.y)} for row in locations],
                     "roads": self._roads(session)}
            settings = self._settings_dict(self._settings_row(session))
            return [self._parcel_dict(row) for row in parcels], graph, settings

    def add_parcel(self, draft: ParcelDraft) -> dict[str, Any]:
        data = draft.model_dump()
        with self._sessions.begin() as session:
            if not data["id"]:
                max_number = 0
                for code in session.scalars(select(ParcelRecord.parcel_code).where(ParcelRecord.organization_id == self._org)):
                    if code.startswith("PKG-") and code[4:].isdigit():
                        max_number = max(max_number, int(code[4:]))
                data["id"] = f"PKG-{max_number + 1:04d}"
            if self._parcel_by_code(session, data["id"]) is not None:
                raise ApiError(409, "duplicate_id", f"Parcel ID '{data['id']}' already exists")
            location = self._location_by_name(session, data["destination"])
            if location is None:
                raise ApiError(422, "unknown_destination", f"Destination '{data['destination']}' is not a location in the road network")
            row = self._new_parcel(data, location)
            session.add(row)
            try:
                session.flush()
            except IntegrityError:
                raise ApiError(409, "duplicate_id", f"Parcel ID '{data['id']}' already exists") from None
        return data

    def _new_parcel(self, data: dict[str, Any], location: LocationRecord | None) -> ParcelRecord:
        return ParcelRecord(organization_id=self._org, parcel_code=data["id"], destination_name=data["destination"],
            destination_location_id=location.id if location else None, weight_kg=data["weight"],
            priority=data["priority"], deadline=datetime.strptime(data["deadline"], "%Y-%m-%dT%H:%M"),
            declared_value=data["value"], status=data["status"])

    def update_parcel(self, parcel_id: str, parcel: Parcel) -> dict[str, Any]:
        data = parcel.model_dump()
        with self._sessions.begin() as session:
            row = self._parcel_by_code(session, parcel_id)
            if row is None:
                raise ApiError(404, "parcel_not_found", f"Parcel '{parcel_id}' does not exist")
            location = self._location_by_name(session, data["destination"])
            if location is None:
                raise ApiError(422, "unknown_destination", f"Destination '{data['destination']}' is not a location in the road network")
            row.destination_name, row.destination_location_id = data["destination"], location.id
            row.weight_kg, row.priority = data["weight"], data["priority"]
            row.deadline = datetime.strptime(data["deadline"], "%Y-%m-%dT%H:%M")
            row.declared_value, row.status = data["value"], data["status"]
            session.flush()
        data["id"] = parcel_id
        return data

    def delete_parcel(self, parcel_id: str) -> None:
        with self._sessions.begin() as session:
            row = self._parcel_by_code(session, parcel_id)
            if row is None:
                raise ApiError(404, "parcel_not_found", f"Parcel '{parcel_id}' does not exist")
            session.delete(row)

    def replace_parcels(self, parcels: list[dict[str, Any]]) -> None:
        if len(parcels) > 10_000:
            raise ApiError(413, "resource_limit", "Planner supports at most 10,000 parcels per workspace")
        validated = [Parcel.model_validate(item).model_dump() for item in parcels]
        ids = [row["id"] for row in validated]
        if len(ids) != len(set(ids)):
            raise ApiError(409, "duplicate_id", "Parcel IDs must be unique")
        with self._sessions.begin() as session:
            locations = {row.name: row for row in self._locations(session)}
            missing = sorted({p["destination"] for p in validated} - locations.keys())
            if missing:
                raise ApiError(422, "unknown_destination", f"Unknown parcel destination(s): {', '.join(missing)}")
            session.execute(delete(ParcelRecord).where(ParcelRecord.organization_id == self._org))
            session.add_all(self._new_parcel(item, locations[item["destination"]]) for item in validated)

    def add_location(self, location: Location) -> None:
        with self._sessions.begin() as session:
            if self._location_by_name(session, location.name) is not None:
                raise ApiError(409, "duplicate_location", f"Location '{location.name}' already exists")
            session.add(LocationRecord(organization_id=self._org, name=location.name, x=Decimal(str(location.x)), y=Decimal(str(location.y))))

    def remove_location(self, name: str) -> int:
        with self._sessions.begin() as session:
            row = self._location_by_name(session, name)
            if row is None:
                raise ApiError(404, "unknown_location", f"Unknown location '{name}'")
            settings = self._settings_row(session)
            configured_depot = settings.depot_name if settings else DEFAULT_SETTINGS["depot"]
            if configured_depot == name:
                raise ApiError(409, "depot_protected", "The depot cannot be removed. Choose another depot first.")
            affected = session.scalar(select(func.count()).select_from(ParcelRecord)
                                      .where(ParcelRecord.organization_id == self._org,
                                             ParcelRecord.destination_name == name)) or 0
            session.delete(row)
            return int(affected)

    def add_road(self, road: Road) -> None:
        with self._sessions.begin() as session:
            locations = {row.name: row for row in self._locations(session)}
            if road.a not in locations or road.b not in locations:
                raise ApiError(422, "unknown_location", "Road endpoints must both exist in the road network")
            trial = Graph()
            trial.add_node(road.a)
            trial.add_node(road.b)
            trial.add_edge(road.a, road.b, road.weight, road.bidirectional)
            existing = session.scalars(select(RoadRecord).where(RoadRecord.organization_id == self._org,
                or_(RoadRecord.location_a_id == locations[road.a].id, RoadRecord.location_a_id == locations[road.b].id))).all()
            for item in existing:
                if {item.location_a_id, item.location_b_id} == {locations[road.a].id, locations[road.b].id}:
                    session.delete(item)
            session.add(RoadRecord(organization_id=self._org, location_a_id=locations[road.a].id,
                                   location_b_id=locations[road.b].id,
                                   weight=Decimal(str(road.weight)), bidirectional=road.bidirectional))

    def remove_road(self, a: str, b: str) -> None:
        with self._sessions.begin() as session:
            names = {row.name: row.id for row in self._locations(session)}
            if a not in names or b not in names:
                raise ApiError(404, "road_not_found", f"No road between '{a}' and '{b}'")
            rows = session.scalars(select(RoadRecord).where(RoadRecord.organization_id == self._org, or_(
                (RoadRecord.location_a_id == names[a]) & (RoadRecord.location_b_id == names[b]),
                (RoadRecord.location_a_id == names[b]) & (RoadRecord.location_b_id == names[a])))).all()
            if not rows:
                raise ApiError(404, "road_not_found", f"No road between '{a}' and '{b}'")
            for row in rows:
                session.delete(row)

    def update_settings(self, patch: dict) -> dict[str, Any]:
        patch = {key: value for key, value in patch.items() if value is not None}
        with self._sessions.begin() as session:
            row = self._settings_row(session)
            values = {**DEFAULT_SETTINGS, **(self._settings_dict(row) if row else {}), **patch}
            depot = self._location_by_name(session, values["depot"])
            if depot is None:
                raise ApiError(422, "unknown_location", f"Depot '{values['depot']}' is not in the road network")
            if row is None:
                row = PlannerSettingsRecord(organization_id=self._org)
                session.add(row)
            row.capacity_kg = values["capacity"]
            row.depot_name, row.depot_location_id = values["depot"], depot.id
            row.dispatch_time = datetime.strptime(values["dispatch_time"], "%Y-%m-%dT%H:%M")
            row.speed_kmph, row.service_minutes = Decimal(str(values["speed_kmph"])), values["service_minutes"]
            session.flush()
            return self._settings_dict(row)

    def set_result(self, key: str, value: Optional[dict[str, Any]]) -> None:
        if key == "last_result":
            with self._sessions.begin() as session:
                session.execute(update(OptimizationRun).where(OptimizationRun.organization_id == self._org)
                                .values(is_current=False))
                if value is None:
                    return
                run = OptimizationRun(organization_id=self._org, status=value["status"], capacity_kg=value["capacity"],
                    depot_name=value["depot"], selected_count=len(value["selected"]),
                    used_weight_kg=value["used_weight"], total_value=value["total_value"],
                    total_distance_km=Decimal(str(value["route"]["total_distance"])), result_data=value)
                session.add(run)
                session.flush()
                route = value["route"]
                plan = RoutePlan(optimization_run_id=run.id, depot_name=route["depot"],
                    returned_to_depot=route["returned_to_depot"],
                    total_distance_km=Decimal(str(route["total_distance"])))
                session.add(plan)
                session.flush()
                names = {row.name: row.id for row in self._locations(session)}
                legs = {leg["to"]: leg for leg in route["legs"]}
                deliveries = {row["destination"]: row for row in route["deliveries"]}
                parcel_ids = {row.parcel_code: row.record_id for row in session.scalars(
                    select(ParcelRecord).where(ParcelRecord.organization_id == self._org))}
                for sequence, location_name in enumerate(route["order"], start=1):
                    leg = legs.get(location_name, {})
                    delivery = deliveries.get(location_name, {})
                    stop = RouteStop(route_plan_id=plan.id, sequence=sequence,
                        location_id=names.get(location_name), location_name=location_name,
                        leg_distance_km=Decimal(str(leg.get("distance", 0))),
                        cumulative_distance_km=Decimal(str(leg.get("cumulative", 0))),
                        estimated_arrival=delivery.get("eta"))
                    session.add(stop)
                    session.flush()
                    session.add_all(RouteStopParcel(route_stop_id=stop.id,
                        parcel_record_id=parcel_ids.get(code), parcel_code=code)
                        for code in delivery.get("parcels", []))
            return
        if key == "last_benchmark":
            with self._sessions.begin() as session:
                session.execute(update(BenchmarkRun).where(BenchmarkRun.organization_id == self._org)
                                .values(is_current=False))
                if value is not None:
                    session.add(BenchmarkRun(organization_id=self._org, result_data=value))
            return
        raise ValueError(f"Unsupported planner result key: {key}")

    def get_result(self, key: str) -> Optional[dict[str, Any]]:
        model = OptimizationRun if key == "last_result" else BenchmarkRun if key == "last_benchmark" else None
        if model is None:
            raise ValueError(f"Unsupported planner result key: {key}")
        with self._sessions() as session:
            return session.scalar(select(model.result_data).where(model.organization_id == self._org,
                                                                  model.is_current.is_(True))
                                  .order_by(model.created_at.desc()).limit(1))

    def reset_to_sample(self) -> None:
        from ..services import datasets
        from ..models import Parcel as ParcelSchema
        graph = datasets.sample_graph_data()
        destinations = [row["name"] for row in graph["locations"] if row["name"] != "Depot"]
        parcels = datasets.generate_parcels(24, destinations, 2026)
        with self._sessions.begin() as session:
            session.execute(update(OptimizationRun).where(OptimizationRun.organization_id == self._org)
                            .values(is_current=False))
            session.execute(update(BenchmarkRun).where(BenchmarkRun.organization_id == self._org)
                            .values(is_current=False))
            session.execute(delete(RoadRecord).where(RoadRecord.organization_id == self._org))
            session.execute(delete(ParcelRecord).where(ParcelRecord.organization_id == self._org))
            session.execute(delete(LocationRecord).where(LocationRecord.organization_id == self._org))
            location_rows = [LocationRecord(organization_id=self._org, name=item["name"], x=Decimal(str(item["x"])), y=Decimal(str(item["y"]))) for item in graph["locations"]]
            session.add_all(location_rows)
            session.flush()
            by_name = {row.name: row for row in location_rows}
            session.add_all(RoadRecord(organization_id=self._org, location_a_id=by_name[item["a"]].id, location_b_id=by_name[item["b"]].id,
                weight=Decimal(str(item["weight"])), bidirectional=item.get("bidirectional", True)) for item in graph["roads"])
            session.add_all(self._new_parcel(ParcelSchema.model_validate(item).model_dump(), by_name[item["destination"]]) for item in parcels)
            settings = self._settings_row(session)
            if settings is None:
                settings = PlannerSettingsRecord(organization_id=self._org)
                session.add(settings)
            settings.capacity_kg, settings.depot_name = DEFAULT_SETTINGS["capacity"], DEFAULT_SETTINGS["depot"]
            settings.depot_location_id = by_name[settings.depot_name].id
            settings.dispatch_time = datetime.strptime(DEFAULT_SETTINGS["dispatch_time"], "%Y-%m-%dT%H:%M")
            settings.speed_kmph, settings.service_minutes = Decimal(str(DEFAULT_SETTINGS["speed_kmph"])), DEFAULT_SETTINGS["service_minutes"]
