"""Orchestrates geocoding -> one routing call -> station projection -> fuel optimisation."""

from __future__ import annotations

import time

import numpy as np
from django.conf import settings

from . import geocoding, routing_client, station_index
from .fuel_optimizer import InfeasibleRouteError, plan_fuel_stops
from .geometry import RouteLine, simplify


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
) -> dict:
    t0 = time.perf_counter()
    cfg = settings.FUEL_ROUTE
    mpg = cfg["VEHICLE_MPG"]
    range_miles = cfg["VEHICLE_RANGE_MILES"]
    tank_gallons = range_miles / mpg
    start_fuel_gallons = tank_gallons if start_fuel_gallons is None else start_fuel_gallons
    stats = {"routing_api_calls": 0, "geocoding_api_calls": 0, "route_cache_hit": False}

    try:
        start = geocoding.geocode(start_query, stats)
        finish = geocoding.geocode(finish_query, stats)
    except geocoding.GeocodingError as exc:
        raise PlanningError(str(exc), status=400) from exc

    try:
        route = routing_client.get_route(
            (start.latitude, start.longitude), (finish.latitude, finish.longitude), stats
        )
    except routing_client.RoutingError as exc:
        raise PlanningError(str(exc), status=502) from exc

    line = RouteLine(route.coordinates, route.distance_miles)
    stations = station_index.get_index()

    corridors = [corridor_miles] if corridor_miles else [
        cfg["CORRIDOR_MILES"], *cfg["CORRIDOR_FALLBACK_MILES"]
    ]
    last_error: InfeasibleRouteError | None = None
    for corridor in corridors:
        mask, mile, off = line.project(stations.lat, stations.lon, corridor)
        idx = np.flatnonzero(mask)
        try:
            plan = plan_fuel_stops(
                miles=mile[idx].tolist(),
                prices=stations.price[idx].tolist(),
                total_miles=line.total_miles,
                range_miles=range_miles,
                start_fuel_miles=start_fuel_gallons * mpg,
            )
            break
        except InfeasibleRouteError as exc:
            last_error = exc
    else:
        raise PlanningError(
            f"Cannot complete this trip on a {range_miles:.0f}-mile range: {last_error}",
            extra={
                "gap_start_mile": round(last_error.gap_start_mile, 1),
                "gap_end_mile": round(last_error.gap_end_mile, 1),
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
    geometry = simplify(route.coordinates)
    return {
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
            "vehicle_range_miles": range_miles,
            "vehicle_mpg": mpg,
            "station_search_corridor_miles": corridor,
        },
        "meta": {
            **stats,
            "candidate_stations_on_route": int(len(idx)),
            "compute_ms": round((time.perf_counter() - t0) * 1000, 1),
        },
    }
