"""Distance and geocoding provider abstractions for the commercial routing engine.

Only one distance provider ships today: :class:`HaversineEstimator`, which
multiplies the great-circle distance by a documented circuity factor. It is an
ESTIMATE of road distance, never presented as a measured road route. A real
road-network provider (OSRM, a paid matrix API, ...) can be added behind the
same :class:`DistanceProvider` interface once the owner approves and configures it.

Geocoding is deliberately not implemented: the platform never invents
coordinates. :class:`NotConfiguredGeocoder` is the default and reports that a
provider must be configured; addresses without coordinates are reported as
unroutable instead.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol, Sequence

EARTH_RADIUS_M = 6_371_008.8  # IUGG mean Earth radius


@dataclass(frozen=True)
class Point:
    lat: float
    lon: float


def haversine_m(a: Point, b: Point) -> float:
    """Great-circle distance in metres."""
    if a == b:
        return 0.0
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp, dl = p2 - p1, math.radians(b.lon - a.lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


class DistanceProvider(Protocol):
    name: str
    description: str

    def matrix(self, points: Sequence[Point]) -> list[list[int]]:
        """Return an n x n matrix of integer metres (asymmetric allowed)."""


class HaversineEstimator:
    """Straight-line distance x circuity factor (default 1.3, a common urban road/straight ratio).

    Deterministic and offline. Its output is labelled ``estimated`` everywhere it is shown.
    """

    def __init__(self, circuity: float = 1.3) -> None:
        if not 1.0 <= circuity <= 3.0:
            raise ValueError("circuity factor must be between 1.0 and 3.0")
        self.circuity = circuity
        self.name = "haversine_estimate"
        self.description = f"Great-circle distance x {circuity} circuity factor (estimated, not a road route)"

    def matrix(self, points: Sequence[Point]) -> list[list[int]]:
        n = len(points)
        out = [[0] * n for _ in range(n)]
        for i in range(n):
            for j in range(i + 1, n):
                d = int(round(haversine_m(points[i], points[j]) * self.circuity))
                out[i][j] = out[j][i] = d
        return out


class GeocodingNotConfigured(RuntimeError):
    pass


class Geocoder(Protocol):
    name: str

    def geocode(self, line1: str, city: str, postal_code: str | None, country_code: str) -> Point | None: ...


class NotConfiguredGeocoder:
    """Default geocoder: refuses, so no coordinate is ever fabricated."""
    name = "not_configured"

    def geocode(self, line1: str, city: str, postal_code: str | None, country_code: str) -> Point | None:
        raise GeocodingNotConfigured(
            "No geocoding provider is configured. Enter coordinates from a trusted source (customer, "
            "map pin, integration) or configure an approved provider.")


# Average urban speeds (km/h) used when a vehicle has no explicit average speed.
# They are planning assumptions, shown alongside every estimated duration.
DEFAULT_SPEED_KMH = {"bicycle": 12, "cargo_bike": 12, "motorcycle": 25, "car": 25, "van": 22, "truck": 20,
                     "other": 20}


def distance_provider(name: str | None = None) -> DistanceProvider:
    if name in (None, "", "haversine_estimate"):
        return HaversineEstimator()
    raise ValueError(f"Routing provider '{name}' is not available; only 'haversine_estimate' is built in")
