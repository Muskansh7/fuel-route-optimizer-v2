"""Orchestrates geocoding -> one routing call -> station projection -> fuel optimisation."""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict

import numpy as np
from django.conf import settings
from django.core.cache import cache

from . import geocoding, routing_client, station_index
from .fuel_optimizer import InfeasibleRouteError, plan_with_stop_penalty
from .geometry import RouteLine

# Prepared routes (KD-tree etc.) kept in memory so changing a parameter on the
# same trip skips the geometry work. One gunicorn worker -> shared by all threads.
_PREPARED: "OrderedDict[str, RouteLine]" = OrderedDict()
_PREPARED_LOCK = threading.Lock()
_PREPARED_MAX = 32


def _prepared_line(key: str, route) -> RouteLine:
    with _PREPARED_LOCK:
        line = _PREPARED.get(key)
        if line is not None:
            _PREPARED.move_to_end(key)
            return line
    line = RouteLine(route.coordinates, route.distance_miles)
    with _PREPARED_LOCK:
        _PREPARED[key] = line
        while len(_PREPARED) > _PREPARED_MAX:
            _PREPARED.popitem(last=False)
    return line


class PlanningError(Exception):
    def __init__(self, message: str, status: int = 422, extra: dict | None = None):
        super().__init__(message)
        self.status = status
        self.extra = extra or {}


def build_trip_plan(
    start_query: str,
    finish_query: str,
    start_fuel_gallons: float | None = None,
    corridor_miles: float | None = None,
    stop_penalty: float | None = None,
) -> dict:
    t0 = time.perf_counter()
    cfg = settings.FUEL_ROUTE
    mpg = cfg["VEHICLE_MPG"]
    range_miles = cfg["VEHICLE_RANGE_MILES"]
    tank_gallons = range_miles / mpg
    start_fuel_gallons = tank_gallons if start_fuel_gallons is None else start_fuel_gallons
    stop_penalty = cfg["STOP_PENALTY_DOLLARS"] if stop_penalty is None else stop_penalty
    stats = {"routing_api_calls": 0, "geocoding_api_calls": 0, "route_cache_hit": False}
    t_geo = time.perf_counter()

    try:
        start = geocoding.geocode(start_query, stats)
        finish = geocoding.geocode(finish_query, stats)
    except geocoding.GeocodingError as exc:
        raise PlanningError(str(exc), status=400) from exc
    stats["geocoding_ms"] = round((time.perf_counter() - t_geo) * 1000, 1)

    plan_key = "plan:" + hashlib.sha1(
        f"{start.latitude:.5f},{start.longitude:.5f};{finish.latitude:.5f},{finish.longitude:.5f};"
        f"{start_fuel_gallons:.3f};{corridor_miles};{stop_penalty:.3f}".encode()
    ).hexdigest()
    cached = cache.get(plan_key)
    if cached is not None:
        cached["start"]["query"], cached["finish"]["query"] = start.query, finish.query
        cached["meta"] = {
            **stats, "route_cache_hit": True, "plan_cache_hit": True,
            "candidate_stations_on_route": cached["meta"]["candidate_stations_on_route"],
            "compute_ms": round((time.perf_counter() - t0) * 1000, 1),
        }
        return cached

    try:
        route = routing_client.get_route(
            (start.latitude, start.longitude), (finish.latitude, finish.longitude), stats
        )
    except routing_client.RoutingError as exc:
        raise PlanningError(str(exc), status=exc.status) from exc

    line = _prepared_line(routing_client._cache_key(
        (start.latitude, start.longitude), (finish.latitude, finish.longitude)), route)
    stations = station_index.get_index()

    corridors = [corridor_miles] if corridor_miles else [
        cfg["CORRIDOR_MILES"], *cfg["CORRIDOR_FALLBACK_MILES"]
    ]
    last_error: InfeasibleRouteError | None = None
    for corridor in corridors:
        mask, mile, off = line.project(stations.lat, stations.lon, corridor)
        idx = np.flatnonzero(mask)
        try:
            plan = plan_with_stop_penalty(
                miles=mile[idx].tolist(),
                prices=stations.price[idx].tolist(),
                total_miles=line.total_miles,
                range_miles=range_miles,
                start_fuel_miles=start_fuel_gallons * mpg,
                mpg=mpg,
                stop_penalty=stop_penalty,
            )
            break
        except InfeasibleRouteError as exc:
            last_error = exc
    else:
        lat, lon = line.point_at_mile(last_error.gap_start_mile)
        raise PlanningError(
            f"This trip can't be done on a {range_miles:.0f}-mile tank: the price list has no "
            f"station within {range_miles:.0f} miles after mile {last_error.gap_start_mile:.0f} "
            f"of the route (near {lat:.3f}, {lon:.3f}), even {corridors[-1]:g} miles off the road.",
            extra={
                "gap_start_mile": round(last_error.gap_start_mile, 1),
                "gap_location": {"latitude": round(lat, 4), "longitude": round(lon, 4)},
            },
        )

    stops = []
    total_cost = 0.0
    total_gallons = 0.0
    for n, p in enumerate(plan.purchases, start=1):
        k = idx[p.station_index]
        rec = stations.records[k]
        gallons = p.miles_of_fuel / mpg
        cost = gallons * p.price
        total_cost += cost
        total_gallons += gallons
        stops.append(
            {
                "stop_number": n,
                "station_id": rec["opis_id"],
                "name": rec["name"],
                "address": rec["address"],
                "city": rec["city"],
                "state": rec["state"],
                "latitude": round(rec["latitude"], 6),
                "longitude": round(rec["longitude"], 6),
                "price_per_gallon": round(p.price, 3),
                "route_mile": round(p.mile, 1),
                "distance_from_route_miles": round(float(off[k]), 1),
                "gallons_purchased": round(gallons, 2),
                "cost": round(cost, 2),
            }
        )

    trip_gallons = line.total_miles / mpg
    geometry = line.output_geometry()
    result = {
        "start": start.as_dict(),
        "finish": finish.as_dict(),
        "route": {
            "distance_miles": round(line.total_miles, 1),
            "duration_hours": round(route.duration_hours, 2),
            "geometry": {"type": "LineString", "coordinates": geometry},
        },
        "fuel_stops": stops,
        "summary": {
            "total_fuel_cost": round(total_cost, 2),
            "total_gallons_purchased": round(total_gallons, 2),
            "number_of_fuel_stops": len(stops),
            "trip_fuel_used_gallons": round(trip_gallons, 2),
            "starting_fuel_gallons": round(start_fuel_gallons, 2),
            "fuel_left_at_arrival_gallons": round(plan.fuel_at_arrival_miles / mpg, 2),
            "average_price_paid": round(total_cost / total_gallons, 3) if total_gallons else None,
            "cheapest_possible_fuel_cost": round(plan.cheapest_possible_cost or 0.0, 2),
            "stop_penalty_dollars": stop_penalty,
            "vehicle_range_miles": range_miles,
            "vehicle_mpg": mpg,
            "station_search_corridor_miles": corridor,
        },
        "meta": {
            **stats,
            "plan_cache_hit": False,
            "candidate_stations_on_route": int(len(idx)),
            # Total server time, and the part that is our own work (not waiting on APIs).
            "compute_ms": round((time.perf_counter() - t0) * 1000, 1),
            "planning_ms": round(
                (time.perf_counter() - t0) * 1000 - stats.get("routing_ms", 0) - stats["geocoding_ms"], 1
            ),
        },
    }
    cache.set(plan_key, result, cfg["ROUTE_CACHE_SECONDS"])
    return result
