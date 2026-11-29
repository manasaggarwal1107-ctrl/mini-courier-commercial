"""Application service coordinating planning repository operations."""
from __future__ import annotations

from typing import Any, Optional

from ..algorithms.graph import Graph
from ..models import Location, Parcel, ParcelDraft, Road
from ..repositories.planning import PlanningRepository


class PlannerService:
    """Stable application-facing boundary used by HTTP handlers and workflows."""

    def __init__(self, repository: PlanningRepository) -> None:
        self._repository = repository

    @property
    def state(self) -> dict[str, Any]:
        return self._repository.state

    def planning_snapshot(self) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        return self._repository.planning_snapshot()

    def parcels(self) -> list[dict[str, Any]]: return self._repository.parcels()
    def list_parcels_page(self, *, limit: int, offset: int, status: str | None = None) -> tuple[list[dict[str, Any]], int]:
        return self._repository.list_parcels_page(limit=limit, offset=offset, status=status)
    def location_names(self) -> set[str]: return self._repository.location_names()
    def graph_data(self) -> dict[str, Any]: return self._repository.graph_data()
    def graph(self) -> Graph: return self._repository.graph()
    def settings(self) -> dict[str, Any]: return self._repository.settings()
    def has_settings_record(self) -> bool: return self._repository.has_settings_record()
    def add_parcel(self, draft: ParcelDraft) -> dict[str, Any]: return self._repository.add_parcel(draft)
    def update_parcel(self, parcel_id: str, parcel: Parcel) -> dict[str, Any]: return self._repository.update_parcel(parcel_id, parcel)
    def delete_parcel(self, parcel_id: str) -> None: self._repository.delete_parcel(parcel_id)
    def replace_parcels(self, parcels: list[dict[str, Any]]) -> None: self._repository.replace_parcels(parcels)
    def add_location(self, location: Location) -> None: self._repository.add_location(location)
    def remove_location(self, name: str) -> int: return self._repository.remove_location(name)
    def add_road(self, road: Road) -> None: self._repository.add_road(road)
    def remove_road(self, a: str, b: str) -> None: self._repository.remove_road(a, b)
    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]: return self._repository.update_settings(patch)
    def set_result(self, key: str, value: Optional[dict]) -> None: self._repository.set_result(key, value)
    def get_result(self, key: str) -> Optional[dict]: return self._repository.get_result(key)
    def reset_to_sample(self) -> None: self._repository.reset_to_sample()


class DatabaseNotConfigured:
    """Fail closed when the database URL has not been supplied."""

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError("COURIER_DATABASE_URL is required for the PostgreSQL-backed application")
