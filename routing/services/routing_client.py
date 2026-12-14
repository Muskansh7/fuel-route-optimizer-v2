"""
Thin client for the OSRM routing API (free, no API key).

One HTTP request returns the full road geometry, distance and duration.
Results are cached, so repeated requests for the same trip make no call at all.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass

import requests
from django.conf import settings
from django.core.cache import cache

METERS_PER_MILE = 1609.344
logger = logging.getLogger(__name__)


class RoutingError(Exception):
    """Raised when the routing service cannot produce a driving route."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


@dataclass
class Route:
    coordinates: list[list[float]]  # [[lon, lat], ...] as returned by OSRM / GeoJSON
    distance_miles: float
    duration_hours: float


def _cache_key(start: tuple[float, float], finish: tuple[float, float]) -> str:
    raw = f"{start[0]:.5f},{start[1]:.5f};{finish[0]:.5f},{finish[1]:.5f}"
    return "osrm-route:" + hashlib.sha1(raw.encode()).hexdigest()


def get_route(
    start: tuple[float, float], finish: tuple[float, float], stats: dict | None = None
) -> Route:
    """start/finish are (lat, lon). Increments stats['routing_api_calls'] on a real call."""
    key = _cache_key(start, finish)
    cached = cache.get(key)
    if cached is not None:
        if stats is not None:
            stats["route_cache_hit"] = True
        return cached

    cfg = settings.FUEL_ROUTE
    url = (
        f"{cfg['OSRM_BASE_URL'].rstrip('/')}/route/v1/driving/"
        f"{start[1]:.6f},{start[0]:.6f};{finish[1]:.6f},{finish[0]:.6f}"
    )
    if stats is not None:
        stats["routing_api_calls"] = stats.get("routing_api_calls", 0) + 1
    try:
        resp = requests.get(
            url,
            params={"overview": "full", "geometries": "geojson", "steps": "false"},
            headers={"User-Agent": cfg["HTTP_USER_AGENT"]},
            timeout=cfg["HTTP_TIMEOUT_SECONDS"],
        )
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("OSRM request failed: %s", exc)
        raise RoutingError("The routing service didn't respond. Try again in a moment.") from exc

    code = data.get("code")
    if code in {"NoRoute", "NoSegment"}:
        raise RoutingError(
            "There is no drivable road route between these two places.", status=422
        )
    if resp.status_code != 200 or code != "Ok" or not data.get("routes"):
        logger.warning("OSRM returned %s: %s", resp.status_code, data)
        raise RoutingError("The routing service couldn't build this route. Try again in a moment.")

    best = data["routes"][0]
    route = Route(
        coordinates=best["geometry"]["coordinates"],
        distance_miles=best["distance"] / METERS_PER_MILE,
        duration_hours=best["duration"] / 3600.0,
    )
    cache.set(key, route, cfg["ROUTE_CACHE_SECONDS"])
    return route
